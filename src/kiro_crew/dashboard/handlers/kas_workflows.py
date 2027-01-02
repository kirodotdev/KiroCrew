"""Dashboard routes for KAS's own workflow engine (``/api/workflows/kas/*``).

Served only while the configured agent backend brings its own engine AND the
operator turned on ``agent.kas_workflows`` (the single opt-in,
:func:`kiro_crew.kas_workflows.engine.kas_workflows_enabled`); otherwise every
route answers 409 ``engine_not_kas`` and Crew's own ``/api/workflows/*`` routes
apply.

A run's parent is a visible chat: the one the person is in, or one the client
opened the normal way (``POST /api/chat/slots`` with the run's title, folder and
project). The launch route names it and starts the run at once on that chat's
own Kiro Agent session (``KasWorkflowRouter.start_in_session``), beside any turn
the chat is running; no turn is queued for it.

Every route is the dashboard OWNER's: these start runs that execute tools, and
answer the permission prompts those tools raise. An app reaches only the runs of a
chat it owns (:func:`_app_chat_refusal`), on four routes: that chat's runs, a step's
question, Resume and Stop, and, with its ``sessionApproval`` grant, a step's
permission request answered once. Every other app request is refused.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import re
from typing import Any, Awaitable, Callable

from aiohttp import web

from kiro_crew.dashboard import owed_tabs
from kiro_crew.dashboard.chat_utils_injected_rows import DRAINS_ALONE_META, KAS_MARKER_META_KEY
from kiro_crew.dashboard.handlers.workflows import (
    _audit_authorization,
    _error,
    _json_response_off_loop,
    _redact_obj,
)

logger = logging.getLogger(__name__)


#: Operations that only READ a run the router already holds. When the switch is
#: off these stay available (together with Stop) so a run still in flight can be
#: viewed and halted, while launching and controlling it are refused (gap 5).
_READ_ONLY_WHEN_HELD = frozenset(
    {
        "workflow.kas.state",
        "workflow.kas.run",
        "workflow.kas.slot_runs",
        "workflow.kas.step_transcript",
        "workflow.kas.runs",
    }
)


#: The run controls an app may send to a run of a chat it owns.
_APP_CONTROLS = frozenset({"resume", "cancel"})

#: The options an app may pick on a step's permission request: each covers this one call.
_APP_ANSWER_KINDS = frozenset({"allow_once", "reject_once"})


async def _app_chat_refusal(request: web.Request, operation: str, chat: str) -> web.Response | None:
    """None when the requesting app owns the chat *chat* on its own session, else the refusal.

    After a restart the request first waits for the app's own chat to be back
    (``slot_ownership.hold_for_chats``); any other name is refused at once.
    """
    from kiro_crew.dashboard.slot_ownership import app_owns_slot_session, hold_for_chats

    if chat:
        waited = await hold_for_chats(request, chat)
        if waited is not None:
            return waited
        state = request.app.get("state")
        slot = state.get_slot(chat) if state is not None else None
        if app_owns_slot_session(request["app"], slot):
            return None
    error = "app tokens cannot use Kiro Workflows routes"
    _audit_authorization(request, operation, "denied", error=error)
    return _error("dashboard user required", "dashboard_user_required", 403)


async def _chat_of_run(workflow_id: str) -> str:
    """The chat run *workflow_id* belongs to, ``""`` for none; builds no router."""
    from kiro_crew.kas_workflows.router import built_router

    router = built_router()
    if router is None or not workflow_id:
        return ""
    return await router.chat_of_run(workflow_id) or ""


async def _refusal(
    request: web.Request, operation: str, *, app_chat: str = ""
) -> web.Response | None:
    """Owner-only, and only while KAS owns workflows AND the operator opted in.

    An app passes the first half only for a route that names the chat *app_chat*
    it owns (:func:`_app_chat_refusal`).

    When the switch is off we are normally exactly origin/main: every route
    answers 409 ``engine_not_kas``. The one exception (gap 5): on a Kiro Agent
    backend where the router still holds a run the operator turned the feature
    off under, the run's READS and its Stop stay open so it can be viewed and
    halted; launch/resume/retry/grant/answers are still refused. With no held
    run — or on any other backend — nothing is open, so OFF is origin/main.
    """
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
    from kiro_crew.kas_workflows.engine import kas_workflows_enabled

    if request.get("app"):
        denied = await _app_chat_refusal(request, operation, app_chat)
    else:
        denied = await require_owner_dashboard_request(request, operation)
    if denied is not None:
        return denied
    config = await asyncio.to_thread(KiroCrewConfig.load)
    if kas_workflows_enabled(config):
        return None
    # Switch off. Read-only-held-run mode only on a Kiro Agent backend that still
    # holds at least one run; otherwise refuse everything (origin/main shape).
    refused = switched_off_text(config)
    if refused == _OFF_WITH_HELD_RUNS:
        if operation in _READ_ONLY_WHEN_HELD:
            return None
        if operation == "workflow.kas.control" and request.match_info.get("action") == "cancel":
            return None
    return _error(refused, "engine_not_kas", 409)


#: What a route answers with the switch off on a Kiro Agent backend that holds a run.
_OFF_WITH_HELD_RUNS = "Kiro Workflows is turned off. Until it is on again, you can only stop a run"


def switched_off_text(config: Any) -> str:
    """The sentence every route answers while :func:`_refusal`'s gate is off, for *config*.

    The held-run sentence on a Kiro Agent backend whose router still holds a run,
    otherwise the unavailable one. A chat turn whose reconnect message waited in
    the queue until the switch went off shows the same sentence.
    """
    from kiro_crew.kas_workflows.engine import backend_brings_kas_workflows

    agent = getattr(config, "agent", None)
    if backend_brings_kas_workflows(getattr(agent, "acp_backend", "")):
        from kiro_crew.agent_sdk.kas_workflows_driver import existing_router

        # A router nothing built holds no run, so this builds none.
        router = existing_router()
        if router is not None and router.rows():
            return _OFF_WITH_HELD_RUNS
    return "Kiro Agent is not the selected agent, so its workflows are unavailable"


_INVALID_CWD = (
    "cwd must be an existing project directory inside your home directory, "
    "the gateway's project directory or a recent project"
)


def _project_dir(raw: Any, *, server_held: str = "") -> str | None:
    """*raw* as an existing, non-sensitive project directory under an allowed root, or None.

    The roots are server-held (home, the gateway's project directory, the
    recent-projects list); *server_held* adds one more, for a value the gateway
    itself holds (a chat's own project), never one taken from the request.
    Blocking: it reads the recent-projects file and resolves every root, so a
    route runs it with ``asyncio.to_thread``, as it does :func:`_recipe_dir_allowed`.
    """
    from kiro_crew.kas_workflows.project_root import allowed_project_roots, confine_project_dir

    extra = [server_held] if server_held else []
    return confine_project_dir(raw, allowed_project_roots(extra))


def _keeps_its_mode(request: web.Request) -> bool:
    """Whether a run this caller starts or directs takes its chat's mode: the machine
    owner's own request does, a Shared Crew teammate's or a relayed pane's does not
    (``deny_override.steer_keeps_following``)."""
    from kiro_crew.dashboard.deny_override import steer_keeps_following

    return steer_keeps_following(request, request.app.get("state"))


def _teammate_fence(request: web.Request) -> Any:
    """``deny_override.teammate_still_acting`` for a teammate's request, for the router to
    ask after its own waits; ``None`` for anyone else."""
    from kiro_crew.dashboard.deny_override import teammate_still_acting
    from kiro_crew.shared_crew.teammate_access import is_shared_crew_teammate

    return (lambda: teammate_still_acting(request)) if is_shared_crew_teammate(request) else None


async def _noted(request: web.Request, workflow_id: str = "", slot_key: str = "") -> Any:
    """Note the teammate behind *request* in the chat run *workflow_id* (or the chat
    *slot_key*) belongs to, before their words or orders reach the run
    (``deny_override.note_or_refusal``): what comes through a restart from that chat then
    asks. ``None`` to go on, also for a run the router does not hold (it refuses that
    itself); else the refusal to send. The caller rechecks what the wait could change."""
    from kiro_crew.cron_service import run_mode
    from kiro_crew.dashboard import deny_override

    if not slot_key and workflow_id:
        from kiro_crew.kas_workflows.router import get_router

        try:
            router = get_router()
            if not router.holds_run(workflow_id):
                return None  # a run nobody here holds: the router refuses it, unsent
            slot_key = router.slot_of(workflow_id) or ""
        except Exception:  # noqa: BLE001 -- no chat: the words are refused
            slot_key = ""
    # Words or orders to a workflow of a routine: the same as writing into its chat.
    run_mode.take_back(slot_key)
    return await deny_override.note_or_refusal(request.app.get("state"), request, "", slot_key)


def _router_error(exc: Exception) -> web.Response:
    from kiro_crew.kas_workflows.router import KasWorkflowError

    if isinstance(exc, KasWorkflowError):
        return _error(str(_redact_obj(str(exc))), "kas_workflow_error", 409)
    logger.warning("KAS workflow route failed", exc_info=True)
    return _error("Kiro Workflows request failed", "kas_workflow_failed", 500)


async def _body(request: web.Request) -> dict[str, Any] | None:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return None
    return body if isinstance(body, dict) else None


def _marker_queue_meta() -> dict[str, Any]:
    """Meta for a reconnect or observe marker: it drains alone, and its row says what it is.

    Turn admission knows each marker only when it is the whole prompt, so a
    queued marker never merges with another queued message, whatever
    ``dashboard.merge_queued_messages`` says. On a chat now on another harness the
    mark is also how turn admission knows the router sent it
    (``kas_workflow_turn._router_sent``). ``KAS_MARKER_META_KEY`` reaches the
    marker's row, queued or not, so the dashboard draws that row as a workflow notice
    and a person's message with the same text as the person's.
    """
    return {DRAINS_ALONE_META: True, KAS_MARKER_META_KEY: True}


def _marker_runner() -> Callable[..., Any]:
    """The chat runner of a reconnect or observe marker that starts at once on an idle chat.

    Its turn is marked as the router's (``_router_marker``), as :func:`_marker_queue_meta`
    marks the queue entry of one that waits, so a chat now on another harness has the
    router answer it instead of sending it to the model.
    """
    from kiro_crew.dashboard.chat import _run_chat

    return functools.partial(_run_chat, _router_marker=True)


async def _send_reconnect(state: Any, router: Any, slot_key: str) -> bool:
    """Send *slot_key*'s chat a reconnect turn; False when the chat is gone.

    A chat restored at gateway start has not read its transcript window yet, and
    queuing a turn reads it; the window is loaded off the loop first
    (``load_window_off_loop``), as every reader of a live chat does. A caller
    that decides on the chat's state first (busy, the gateway stopping) loads
    the window before that check, so this load returns without suspending and
    nothing runs between the check and the queued turn.
    """
    from kiro_crew.dashboard.state import load_window_off_loop

    slot = state.get_slot(slot_key) if state is not None else None
    if slot is None:
        return False
    await load_window_off_loop(slot)
    slot = state.get_slot(slot_key)
    if slot is None:
        return False
    slot.enqueue_or_run_prompt(
        router.prepare_reconnect(slot_key),
        _marker_runner(),
        state,
        extra_meta=_marker_queue_meta(),
    )
    state.push_slots_update()
    return True


def _busy_or_paused(slot: Any) -> bool:
    """Whether a marker turn sent to *slot* now would wait: its turn runs, or Pause all holds it.

    The senders skip such a chat instead of queuing behind it. Its runs
    reattach on its next ordinary turn (``schedule_reattach``), which for a held
    chat comes after Resume all.
    """
    from kiro_crew import crew_pause

    return bool(getattr(slot, "running", False)) or crew_pause.holds_automatic(slot)


def boot_recovery_enabled(config: Any) -> bool:
    """Boot recovery runs only on KAS, and only with the KAS workflows switch on.

    One gateway setting now, ``agent.kas_workflows``, read through the shared
    :func:`kiro_crew.kas_workflows.engine.kas_workflows_enabled` gate (there is no
    longer a per-device preview flag to miss).
    """
    from kiro_crew.kas_workflows.engine import kas_workflows_enabled

    return kas_workflows_enabled(config)


async def recover_runs_on_boot(
    state: Any,
    *,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    load_config: Callable[[], Any] | None = None,
) -> list[tuple[str, str, str]]:
    """At gateway start, reattach the chats of this gateway's interrupted runs.

    Waits out KAS's owner-abandonment window first, so the previous gateway's
    runs read stale to KAS. Then re-reads the gate (the operator may have
    changed it meanwhile) and hands the router the open chats' project folders
    to list first, and this gateway's chats: one reconnect turn per chat,
    awaited, so the router's concurrency bound holds. A chat whose turn runs or
    that Pause all holds gets none (:func:`_busy_or_paused`). Never calls
    ``resumeAll`` (see :meth:`KasWorkflowRouter.recover_on_boot`).
    """
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.kas_workflows import router as router_mod

    reader = load_config or KiroCrewConfig.load
    if not boot_recovery_enabled(await asyncio.to_thread(reader)):
        return []
    await sleep(router_mod.OWNER_ABANDON_SECS + router_mod.BOOT_RECOVERY_SLACK_SECS)
    if not boot_recovery_enabled(await asyncio.to_thread(reader)):
        return []
    if state is not None and not await owed_tabs.wait_for_all(state, None):
        # The gateway stops: its chats are neither here nor closed.
        return []
    router = router_mod.get_router()

    def chat_exists(slot_key: str) -> bool:
        return state is not None and state.get_slot(slot_key) is not None

    async def reconnect(slot_key: str) -> bool:
        from kiro_crew.dashboard.state import load_window_off_loop

        slot = state.get_slot(slot_key) if state is not None else None
        if slot is None:
            return False
        await load_window_off_loop(slot)  # before the busy check (_send_reconnect)
        slot = state.get_slot(slot_key)
        if slot is None:
            return False
        if _busy_or_paused(slot):
            # Its own next turn reattaches it (KasWorkflowRouter.schedule_reattach).
            return False
        if not await _send_reconnect(state, router, slot_key):
            return False
        task = getattr(slot, "task", None)
        if isinstance(task, asyncio.Future):
            try:
                await asyncio.wait_for(
                    asyncio.shield(task), timeout=router_mod.BOOT_RECOVERY_TURN_SECS
                )
            except Exception:  # noqa: BLE001 -- a timeout or a failed turn reports itself
                logger.debug("boot reconnect turn for %s did not settle", slot_key)
        return True

    return await router.recover_on_boot(
        chat_exists,
        reconnect,
        folders=_open_chat_folders(state),
        channel_tabs=_bound_channel_tabs(state),
    )


def _bound_channel_tabs(state: Any) -> dict[str, str]:
    """Each open tab bound to a channel session, by that session's key.

    Only a tab that IS the channel's conversation counts: a slot that merely carries
    a channel-shaped name, bound to nothing or elsewhere, is not
    (:func:`~kiro_crew.dashboard.channel_slots.linked_channel_slot`).
    """
    from kiro_crew.dashboard.channel_slots import linked_channel_slot

    slots = getattr(state, "_slots", None)
    if not isinstance(slots, dict):
        return {}
    tabs: dict[str, str] = {}
    for slot in list(slots.values()):
        linked = getattr(slot, "linked_session_key", "") or ""
        if linked and linked_channel_slot(state, linked) is slot:
            tabs[linked] = slot.key
    return tabs


def _open_chat_folders(state: Any) -> list[str]:
    """The project folder of each open chat that has one, for boot recovery to list."""
    slots = getattr(state, "_slots", None)
    if not isinstance(slots, dict):
        return []
    return [str(slot.project) for slot in list(slots.values()) if getattr(slot, "project", "")]


#: The one boot-recovery task this process started (cancelled at shutdown).
_BOOT_RECOVERY: list[asyncio.Task] = []


def start_kas_boot_recovery(state: Any) -> None:
    """Start :func:`recover_runs_on_boot` once per process, off the boot path.

    It waits out KAS's owner window before doing anything, and a failure only
    leaves interrupted runs for their chats' next turn or the next Kiro Agent
    process crash to reconnect.
    """
    if _BOOT_RECOVERY:
        return

    async def _go() -> None:
        try:
            await recover_runs_on_boot(state)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- best effort; reconnect-on-turn still works
            logger.info("KAS workflow boot recovery failed", exc_info=True)

    task = asyncio.create_task(_go(), name="kas-workflow-boot-recovery")
    _BOOT_RECOVERY.append(task)
    tasks = getattr(state, "_background_tasks", None)
    if isinstance(tasks, set):
        tasks.add(task)
        task.add_done_callback(tasks.discard)


def cancel_kas_boot_recovery() -> None:
    for task in _BOOT_RECOVERY:
        if not task.done():
            task.cancel()


def _mark_running_turn(slot: Any, message: str) -> None:
    """Give *slot*'s running turn the origin of the run whose end observe *message* reads.

    Kiro Agent folds a run's end into the turn its parent session is running, so
    that turn reads it and, as an observe turn does (``kas_workflow_turn``), keeps
    the ``--approval yolo`` grant from its later calls and from a run its model
    starts when the run is a channel's or its origin was not kept. The end of a run no
    mode answers for (``RunOrigin.OUTSIDE``) is text of that someone's steered into the
    turn, so a run its model starts is theirs too. The teammates a chat's own run's origin
    holds on (``router_base.HeldOrigin``) join the turn's contributors, checked at each of
    its calls. Read before the router drops the message's token.

    A job started from here on may run work the channel asked for, so the chat is also
    marked as one whose job wakes take no Trust or YOLO
    (``background_tasks.wake_withholds_grants``), turn task or none: a chat that Pause
    all holds or a send has reserved is idle on Kiro Agent's side, whose own turn reads
    the end in its session.
    """
    from kiro_crew.kas_workflows import router as router_mod

    router = getattr(router_mod, "_ROUTER", None)
    origin = router.observe_from_channel(message) if router is not None else None
    if router is not None and getattr(slot, "turn_running", False) is True:
        from kiro_crew.shared_crew.turn_sender import reached

        reached(slot, router.observe_senders(message))
    if not origin:
        return
    from kiro_crew.dashboard.deny_override import mark_others_wrote, mark_wake_foreign

    slot._wake_card_wrote = True
    mark_others_wrote(slot)
    mark_wake_foreign(slot)
    if getattr(slot, "turn_running", False) is True:
        slot._turn_run_from_channel = True
        if origin is router_mod.RunOrigin.OUTSIDE:
            slot._turn_foreign_steered = True


def _note_observed(slot: Any, message: str) -> bool:
    """Add the teammates whose words the run whose end observe *message* reads ran
    (``router.observe_senders``) to *slot*'s list by id (``turn_sender.note_senders``),
    before that end reaches the chat: what comes through a restart from it then asks.
    False when one cannot be named: the observe turn is then not started.

    shortcut: the list is saved at the next flush of the chat, not before the text; save
    it here if a restart in between proves to matter."""
    from kiro_crew.kas_workflows import router as router_mod
    from kiro_crew.shared_crew.turn_sender import note_senders

    router = getattr(router_mod, "_ROUTER", None)
    senders = router.observe_senders(message) if router is not None else ()
    return not senders or note_senders(slot, senders)


def observe_turn_starter(state: Any) -> Any:
    """How the KAS router sends a chat the observe turn for a run's end.

    KAS wakes a run's parent with a model turn only when that session is idle;
    a chat mid-turn has KAS's nudge folded into the turn it is running, so there
    is no separate engine turn to read and the chat is skipped (an observe
    queued behind that turn would only read nothing and say so). A chat that
    Pause all holds is skipped for the same reason: its observe would wait in
    the queue until the pause lifts, long after the engine's turn ended. A
    closed chat is skipped too.

    A chat restored at gateway start has not read its transcript window, and
    queuing a turn reads it. For such a chat the window is read off the loop
    first (``load_window_off_loop``), then the same checks run and the turn is
    queued; when it is not started then, the router's observe token is dropped
    (``take_observe``), as the router drops it for a start refused at once.

    The turn running in a skipped chat reads the run's end, so it inherits the
    run's origin as an observe turn does (:func:`_mark_running_turn`).
    """

    def enqueue(slot: Any, message: str) -> bool:
        started = bool(
            slot.enqueue_or_run_prompt(
                message, _marker_runner(), state, extra_meta=_marker_queue_meta()
            )
        )
        state.push_slots_update()
        return started

    async def start_after_window(slot_key: str, message: str) -> None:
        from kiro_crew.dashboard.state import load_window_off_loop
        from kiro_crew.kas_workflows import router as router_mod

        started = False
        try:
            slot = state.get_slot(slot_key)
            if slot is not None:
                await load_window_off_loop(slot)
                slot = state.get_slot(slot_key)
            named = slot is not None and _note_observed(slot, message)
            # A running turn reads the end whatever is refused here: it takes the origin.
            if slot is not None and _busy_or_paused(slot):
                _mark_running_turn(slot, message)
            elif named:
                started = enqueue(slot, message)
        except Exception:  # noqa: BLE001 -- a chat that cannot take it loses only the view
            logger.warning("KAS workflow observe turn not started for %s", slot_key, exc_info=True)
        router = getattr(router_mod, "_ROUTER", None)
        token = router.observe_token(message) if router is not None else None
        if not started and router is not None and token:
            router.take_observe(slot_key, token)

    def start(slot_key: str, message: str) -> bool:
        slot = state.get_slot(slot_key)
        if slot is None:
            return False
        named = _note_observed(slot, message)
        if _busy_or_paused(slot):
            # Kiro Agent folds the end into the running turn, refused here or not.
            _mark_running_turn(slot, message)
            return False
        if not named:
            return False
        if getattr(slot, "window_pending", False) is not True:
            return enqueue(slot, message)
        task = asyncio.get_running_loop().create_task(start_after_window(slot_key, message))
        tasks = getattr(state, "_background_tasks", None)
        if isinstance(tasks, set):
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        return True

    return start


#: A model id or effort level a launch may name: KAS treats an unknown model as a
#: warning and an unsupported effort as the model's default, so only the shape
#: is checked here.
_OPTION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")


def _launch_options(body: dict[str, Any]) -> dict[str, str] | web.Response:
    """``model`` / ``effort`` from a launch body, or a 400."""
    out: dict[str, str] = {}
    for key in ("model", "effort"):
        raw = body.get(key)
        if raw is None or raw == "" or raw == "auto":
            continue
        if not isinstance(raw, str) or not _OPTION_RE.fullmatch(raw):
            return _error(f"{key} must be a model or effort id", f"invalid_{key}", 400)
        out[key] = raw
    return out


#: KAS's own run-label rules (acp-type-covenant ``WorkflowRunLabelSchema``):
#: at most 100 characters, no control characters, line/paragraph separators or
#: double quotes. KAS REJECTS a label that breaks them, and the label reaches
#: KAS with the launch, so the person's display name is made to fit here
#: instead of failing the launch (the same rewrite KAS's
#: ``sanitizeRunLabelForDisplay`` applies to labels it composes itself).
_RUN_LABEL_MAX_CHARS = 100
_RUN_LABEL_FORBIDDEN_RE = re.compile("[\u0000-\u001f\u007f-\u009f\u2028\u2029]")


def _run_label(raw: Any) -> str | None:
    """A launch's ``runLabel`` made to pass KAS's rules, or None when blank."""
    if not isinstance(raw, str):
        return None
    cleaned = _RUN_LABEL_FORBIDDEN_RE.sub(" ", raw).replace('"', "'").strip()
    return cleaned[:_RUN_LABEL_MAX_CHARS].strip() or None


def _inputs(raw: Any) -> dict[str, str] | None:
    """A launch's inputs when they are an object of strings, else None.

    How many there may be and how long each may be is the router's bound
    (``launch_request``), so a launch past it gets the router's refusal.
    """
    raw = raw or {}
    if not isinstance(raw, dict):
        return None
    out: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            return None
        out[key] = value
    return out


#: A recipe's file lives under ``<root>/.kiro/workflows``. A new recipe's name
#: is also its file stem, so it must be a safe basename: a leading alphanumeric
#: then letters, digits, dots, dashes and underscores (no ``/``, no ``..`` — the
#: leading-alnum rule rejects a name that starts with a dot). Mirrors the
#: extension's ``RECIPE_NAME_PATTERN`` (``workflow-recipe-create.ts``).
_RECIPE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_RECIPE_FILE_SUFFIX = ".workflow.json"
_WORKFLOWS_DIR = (".kiro", "workflows")


def _recipe_name(raw: Any) -> str | None:
    """A recipe name that is a safe file stem, or None."""
    if not isinstance(raw, str):
        return None
    name = raw.strip()
    return name if _RECIPE_NAME_RE.fullmatch(name) else None


def _workflows_dir(scope: Any, cwd: str) -> str | None:
    """The ``.kiro/workflows`` directory a new recipe of *scope* is written to.

    ``workspace`` is under the project *cwd*; ``global`` is under the user's
    home. The path is composed from fixed segments and an already-validated
    name, never from client text, so nothing can escape the workflows dir.
    """
    if scope == "workspace":
        return os.path.join(cwd, *_WORKFLOWS_DIR)
    if scope == "global":
        return os.path.join(os.path.expanduser("~"), *_WORKFLOWS_DIR)
    return None


def _global_workflows_root() -> str:
    """The real ``~/.kiro/workflows`` a global recipe must sit under. Blocking: it resolves home."""
    return os.path.join(os.path.realpath(os.path.expanduser("~")), *_WORKFLOWS_DIR)


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root + os.sep)


def _recipe_dir_allowed(resolved_dir: str, cwd: str, scope: str | None = None) -> bool:
    """Whether the REAL directory *resolved_dir* may hold a recipe Crew writes or removes.

    ``os.makedirs``/``open``/``os.remove`` follow symlinks, so a symlinked
    ``.kiro`` or ``workflows`` could lead them out of the project (workspace) or
    the user's workflows dir (global). *cwd* is already realpath'd by
    :func:`_project_dir`. With no *scope*, either root is allowed (a delete,
    where the recipe's own listing says which it is).
    """
    roots = {
        "workspace": [cwd],
        "global": [_global_workflows_root()],
        None: [cwd, _global_workflows_root()],
    }.get(scope, [])
    return any(_under(resolved_dir, root) for root in roots)


def _recipe_scaffold(name: str) -> str:
    """A minimal recipe that passes KAS validation: one coder step over a prompt.

    The same shape the extension writes (``recipeScaffold``), so a created
    recipe is immediately launchable and editable.
    """
    import json

    recipe = {
        "name": name,
        "description": "Describe what this workflow does.",
        "inputs": {"task": "prompt"},
        "steps": [{"type": "step", "id": "main", "agent": "wf-coder", "prompt": "{{task}}"}],
    }
    return json.dumps(recipe, indent=2) + "\n"


async def api_kas_recipe_detail(request: web.Request) -> web.Response:
    """GET /api/workflows/kas/recipes/detail?cwd=&source= — one recipe with its steps.

    ``source`` must be a recipe KAS lists for ``cwd`` right now (the router
    checks), so no caller can name an arbitrary file to read. A ``.workflow.json``
    recipe answers its steps' agent and prompt text; a bundled or YAML recipe
    answers ``definitionAvailable: false`` with no steps (gap 27).
    """
    refusal = await _refusal(request, "workflow.kas.recipe_detail")
    if refusal is not None:
        return refusal
    cwd = await asyncio.to_thread(_project_dir, request.query.get("cwd"))
    if cwd is None:
        return _error(_INVALID_CWD, "invalid_cwd", 400)
    source = request.query.get("source")
    if not isinstance(source, str) or not source.strip():
        return _error("source is required", "invalid_source", 400)
    from kiro_crew.kas_workflows.router import get_router

    try:
        detail = await get_router().recipe_detail(cwd, source.strip())
    except Exception as exc:  # noqa: BLE001
        return _router_error(exc)
    return web.json_response(_redact_obj(detail))


async def api_kas_recipe_create(request: web.Request) -> web.Response:
    """POST /api/workflows/kas/recipes — {cwd, name, scope: workspace|global}.

    Writes ``<root>/.kiro/workflows/<name>.workflow.json`` with a minimal valid
    scaffold, WITHOUT overwriting an existing file (create-exclusive). ``name``
    must be a safe basename; the directory is composed from fixed segments, so
    the path cannot escape the workflows directory (gap 18).
    """
    refusal = await _refusal(request, "workflow.kas.recipe_create")
    if refusal is not None:
        return refusal
    body = await _body(request)
    if body is None:
        return _error("a JSON object body is required", "invalid_body", 400)
    cwd = await asyncio.to_thread(_project_dir, body.get("cwd"))
    if cwd is None:
        return _error(_INVALID_CWD, "invalid_cwd", 400)
    name = _recipe_name(body.get("name"))
    if name is None:
        return _error(
            "name must start with a letter or digit and use only letters, digits, dots, "
            "dashes and underscores",
            "invalid_name",
            400,
        )
    scope = body.get("scope")
    directory = _workflows_dir(scope, cwd)
    if directory is None:
        return _error("scope must be 'workspace' or 'global'", "invalid_scope", 400)
    # Confine the REAL target. ``os.makedirs`` + ``open('x')`` follow symlinks,
    # so a symlinked ``.kiro`` or ``workflows`` could lead the write out of the
    # project (workspace) or the user's workflows dir (global). Resolve the
    # directory and refuse unless it still sits under the allowed root (``cwd``
    # is already realpath'd by ``_project_dir``).
    resolved_dir = await asyncio.to_thread(os.path.realpath, directory)
    if not await asyncio.to_thread(_recipe_dir_allowed, resolved_dir, cwd, scope):
        return _error(
            "the recipe directory resolves outside the allowed location",
            "recipe_path_escape",
            400,
        )
    path = os.path.join(resolved_dir, name + _RECIPE_FILE_SUFFIX)

    def _write() -> str | None:
        os.makedirs(resolved_dir, exist_ok=True)
        try:
            # Exclusive create: never clobber an existing recipe.
            with open(path, "x", encoding="utf-8") as handle:
                handle.write(_recipe_scaffold(name))
        except FileExistsError:
            return None
        return path

    try:
        written = await asyncio.to_thread(_write)
    except OSError:
        logger.warning("KAS recipe create failed", exc_info=True)
        return _error("The recipe file could not be written", "recipe_write_failed", 500)
    if written is None:
        return _error("A recipe with that name already exists", "recipe_exists", 409)
    _audit_authorization(request, "workflow.kas.recipe_create", f"allowed:{name}")
    return web.json_response({"name": name, "source": written}, status=201)


async def api_kas_recipe_delete(request: web.Request) -> web.Response:
    """DELETE /api/workflows/kas/recipes?cwd=&source= — remove a recipe file.

    ``source`` must be a recipe KAS lists for ``cwd`` right now and NOT read-only
    (built-in / bundled recipes have no file to remove), so only a real,
    editable recipe file is deleted — no caller can name an arbitrary path
    (gap 18).
    """
    refusal = await _refusal(request, "workflow.kas.recipe_delete")
    if refusal is not None:
        return refusal
    cwd = await asyncio.to_thread(_project_dir, request.query.get("cwd"))
    if cwd is None:
        return _error(_INVALID_CWD, "invalid_cwd", 400)
    source = request.query.get("source")
    if not isinstance(source, str) or not source.strip():
        return _error("source is required", "invalid_source", 400)
    source = source.strip()
    from kiro_crew.kas_workflows.router import get_router

    try:
        recipes = await get_router().recipes(cwd)
    except Exception as exc:  # noqa: BLE001
        return _router_error(exc)
    match = next((r for r in recipes if r.get("source") == source), None)
    if match is None:
        return _error("That recipe is not listed for this project", "recipe_unknown", 404)
    if match.get("readOnly"):
        return _error("A built-in recipe cannot be deleted", "recipe_read_only", 409)
    if not (
        isinstance(source, str) and os.path.isabs(source) and source.endswith(_RECIPE_FILE_SUFFIX)
    ):
        return _error("That recipe has no file to delete", "recipe_no_file", 409)
    # KAS lists what it finds under ``.kiro/workflows``, symlinks followed, so a
    # listed file is not yet proof it lives where Crew may remove files: confine
    # the file's REAL directory exactly as create confines its write. Removing
    # a symlinked recipe removes the link, never its target.
    source_dir = await asyncio.to_thread(os.path.realpath, os.path.dirname(source))
    if not await asyncio.to_thread(_recipe_dir_allowed, source_dir, cwd):
        return _error(
            "the recipe file resolves outside the allowed location",
            "recipe_path_escape",
            400,
        )

    def _remove() -> bool:
        try:
            os.remove(source)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return True

    if not await asyncio.to_thread(_remove):
        logger.warning("KAS recipe delete failed", exc_info=True)
        return _error("The recipe file could not be removed", "recipe_delete_failed", 500)
    _audit_authorization(request, "workflow.kas.recipe_delete", "allowed")
    return web.json_response({"deleted": True})


async def api_kas_recipes(request: web.Request) -> web.Response:
    """GET /api/workflows/kas/recipes?cwd= — the recipes KAS offers for a project."""
    refusal = await _refusal(request, "workflow.kas.recipes")
    if refusal is not None:
        return refusal
    cwd = await asyncio.to_thread(_project_dir, request.query.get("cwd"))
    if cwd is None:
        return _error(_INVALID_CWD, "invalid_cwd", 400)
    from kiro_crew.kas_workflows.router import get_router

    try:
        recipes = await get_router().recipes(cwd)
    except Exception as exc:  # noqa: BLE001
        return _router_error(exc)
    return web.json_response(_redact_obj({"recipes": recipes}))


async def api_kas_runs(request: web.Request) -> web.Response:
    """GET /api/workflows/kas/runs?cwd= — a project's runs, from disk."""
    refusal = await _refusal(request, "workflow.kas.runs")
    if refusal is not None:
        return refusal
    cwd = await asyncio.to_thread(_project_dir, request.query.get("cwd"))
    if cwd is None:
        return _error(_INVALID_CWD, "invalid_cwd", 400)
    from kiro_crew.kas_workflows.router import get_router

    router = get_router()
    try:
        runs = await router.runs(cwd)
    except Exception as exc:  # noqa: BLE001
        return _router_error(exc)
    return web.json_response(
        _redact_obj(
            {
                "runs": runs,
                "approvals": router.approvals(),
                "questions": router.questions(),
                "revision": router.revision,
            }
        )
    )


async def api_kas_state(request: web.Request) -> web.Response:
    """GET /api/workflows/kas/state — revision, known runs, approvals, questions.

    Reads only what the router already holds: it starts no process, sends no
    turn and decides no held approval. A chat's mode change re-decides held
    approvals and a process crash reconnects interrupted runs
    (``kas_workflow_triggers``); a client learns of either from the
    ``kas_workflow_revision`` frame on ``/api/ws``.
    """
    refusal = await _refusal(request, "workflow.kas.state")
    if refusal is not None:
        return refusal
    from kiro_crew.kas_workflows.router import get_router

    router = get_router()
    return web.json_response(
        _redact_obj(
            {
                "revision": router.revision,
                "runs": router.rows(),
                "approvals": router.approvals(),
                "questions": router.questions(),
                # The recipe list's own change key: bumped on every KAS
                # ``recipes_changed`` push, so a client invalidates its cached
                # recipe list the moment the set on disk changes (gap 16).
                "recipesRevision": router.recipes_revision,
            }
        )
    )


#: Why a chat whose live session runs on another agent cannot parent a run.
_NOT_ON_KIRO_AGENT = (
    "This chat is not running on Kiro Agent, so it cannot start a Kiro Workflow. "
    "Switch the agent to Kiro Agent and launch it again."
)

#: Why a launch whose chat has no session to start the run on did nothing. It
#: names no command: the person may have typed `/workflow-run` or pressed Launch
#: on a form.
_NO_SESSION_TO_START = (
    "The workflow could not start: this chat has no running session. "
    "Send a message first, then start it again."
)


def _paused_refusal(slot: Any) -> web.Response | None:
    """The 409 ``crew_paused`` answer for a chat Pause all holds, else None.

    Main's send text (``bot_pause.paused_text(slot, "send")``): no run starts
    inside a crew the person paused.
    """
    from kiro_crew import crew_pause

    if not crew_pause.holds_slot(slot):
        return None
    from kiro_crew.bot_pause import paused_text

    return _error(paused_text(slot, "send"), "crew_paused", 409)


def _owed_teardown_stops_launch(state: Any, slot: Any, key: str) -> bool:
    """Whether a teardown *slot* owes would stop the session a run starts on now.

    ``_owed_teardown_stops_session`` for a session registered under *key*. With none
    registered, a reset only project changes set stops nothing: the launch starts
    the session in the chat's project, where the next consume spends that reset
    with no teardown, as after a turn's own claim. Every other owed teardown would
    stop the session the launch starts.
    """
    from kiro_crew.dashboard.chat_runner import _owed_teardown_stops_session

    if not _owed_teardown_stops_session(state, slot):
        return False
    if (
        state.sessions.get_provider(key) is not None
        or state.sessions.is_retiring(key) is True
        or slot._pending_discard_conversation_key
    ):
        return True
    return not getattr(slot, "_pending_reset_project_only", False)


async def _launch_start_refused(slot: Any, key: str) -> bool:
    """Whether the route must not start *slot*'s session, where a turn first waits or sets up.

    Shared Crew fair admission is on (a turn waits to be admitted,
    ``turn_gate.gate_turn``), the session is bound to a session environment (a
    billed remote workspace stays started by the turn's own claim), or an app
    binding applies (a turn runs the per-turn ownership check first). The
    background start stands down in each of these states too.
    """
    from kiro_crew.dashboard.chat_runner import (
        _runs_on_a_session_environment,
        app_agent_binding_applies,
    )
    from kiro_crew.shared_crew.turn_gate import admission_on

    if await admission_on() or app_agent_binding_applies(slot):
        return True
    return await _runs_on_a_session_environment(key)


async def _claim_chat_session(request: web.Request, state: Any, slot: Any, key: str) -> Any:
    """*slot*'s session, claimed by the route the way the background start claims it; None for none.

    The arguments are the background start's (``_slot_session_start``,
    ``_slot_claim``), and the claim is speculative, so the session's first-turn
    observation stays armed for the chat's next turn, whose claim writes the
    session-start context and the first-claim rows. It resumes the chat's saved
    session when the resume hint names one, and once more fresh when the resume is
    refused because nothing is saved; a chat whose saved session cannot be loaded
    this way is refused again. The claim is given back at once, as no turn
    follows, by the background start's own ending (``_keep_claimed_session``).
    None when the bindings leave the start to the first turn, the start is refused
    or fails, or the chat was closed or its bindings changed while the session it
    created started (that session is removed, as the background start removes it).
    """
    from kiro_crew.agent_sdk.kas_project_hooks import person_turn_claim
    from kiro_crew.dashboard.chat_runner import (
        SessionBusyError,
        SpeculativeResumeRefused,
        _keep_claimed_session,
        _slot_claim,
        _slot_session_start,
    )
    from kiro_crew.dashboard.kas_local_commands import _inspect_live_provider
    from kiro_crew.dashboard.request_priority import owner_start_priority

    sessions = state.sessions
    resume = bool(sessions.resumable_hint(key))
    try:
        start = await _slot_session_start(state, slot, key, allow_resume=resume)
        if start is None:
            return None
        claim = await _slot_claim(
            sessions,
            slot,
            key,
            kiro_agent=start.kiro_agent,
            crew_alias=start.crew_alias,
            agent_model=start.agent_model,
        )
        claimed = None
        for speculative_resume in (True, False) if resume else (False,):
            try:
                # The chat's next turn is its person's, as for the background start.
                with person_turn_claim(True):
                    claimed = await sessions.get_or_create(
                        key,
                        speculative=True,
                        speculative_resume=speculative_resume,
                        wait_if_busy=False,
                        start_priority=owner_start_priority(request),
                        **claim.kwargs,
                    )
                break
            except SpeculativeResumeRefused:
                continue
        if claimed is None:
            return None
    except SessionBusyError:
        # A session registered under the key while this claim ran holds its lease:
        # it is the chat's live session.
        return await _inspect_live_provider(state, key)
    except Exception:  # noqa: BLE001 -- a failed start answers as no session
        logger.warning("Kiro Workflows launch: the chat's session did not start", exc_info=True)
        return None
    kept = await _keep_claimed_session(state, slot, sessions, key, claim, claimed, start.bound)
    return claimed[0] if kept else None


class _ChatRebound(Exception):
    """The chat's bindings changed while the route settled its live session."""


async def _settle_idle_chat(state: Any, slot: Any, key: str) -> bool:
    """Settle idle *slot*'s live session as its next turn does before its claim; False to refuse.

    The turn's own steps (``_settle_live_session``) on the bindings resolved as the
    chat's session start resolves them (``_resolve_slot_bindings``). False where a
    turn refuses those bindings, where they change during the settle as the turn's
    binding check compares them (``_chat_binding``, which a model pick the settle
    lands leaves alone), and where the live session is stale against the PreToolUse
    hooks, or is a scheduled run's batch the launch re-projects as a person's turn,
    while another turn holds it (``PROJECTION_BUSY``), since its agent batch would let
    a step make calls those hooks never see.
    """
    from kiro_crew.agent_sdk.spec_hooks import PROJECTION_BUSY
    from kiro_crew.dashboard.chat_runner import (
        _chat_binding,
        _resolve_slot_bindings,
        _settle_live_session,
    )

    bound = _chat_binding(slot)
    resolved = await _resolve_slot_bindings(slot, key)
    if resolved is None:
        return False

    def require_binding() -> None:
        if _chat_binding(slot) != bound:
            raise _ChatRebound

    try:
        settled = await _settle_live_session(
            state,
            slot,
            key,
            resolved.cfg,
            kiro_agent=resolved.kiro_agent,
            crew_alias=resolved.crew_alias,
            agent_model=resolved.agent_model,
            is_slash=False,
            # The dashboard owner's own act, as the route's claim marks it; the route
            # has no claim that re-projects a scheduled run's batch, so it resets it here.
            person_projection=True,
            require_binding=require_binding,
            # The launch claims this session; a background switch is a chat turn's.
            switch_background=False,
        )
    except _ChatRebound:
        return False
    return settled.projection != PROJECTION_BUSY


async def _busy_chat_session_stale(state: Any, slot: Any, key: str) -> bool:
    """Whether busy *slot*'s live session is one its next settle resets; True to refuse.

    A turn that holds or has reserved the chat may not have settled its session yet,
    or settled it before a hook or a default model changed, and the route acts on no
    session a turn holds. So it asks, changing nothing, what that settle would reset
    (``_live_session_stale``) on the bindings resolved as on an idle chat; bindings a
    turn refuses count too.
    """
    from kiro_crew.dashboard.chat_runner import _live_session_stale, _resolve_slot_bindings

    resolved = await _resolve_slot_bindings(slot, key)
    if resolved is None:
        return True
    return await _live_session_stale(
        state,
        slot,
        key,
        kiro_agent=resolved.kiro_agent,
        crew_alias=resolved.crew_alias,
        agent_model=resolved.agent_model,
        is_person=True,
    )


async def _live_chat_provider(request: web.Request, state: Any, slot: Any) -> Any:
    """*slot*'s live session provider, or the session the route brings up the way a turn does.

    Under the chat's switch lock, as a turn's cold start holds it, so no project,
    agent or model switch lands between the bindings read and the claim. First
    what a chat turn runs before its claim, so the run starts on the session the
    chat's next turn keeps: on an idle chat, every step a turn takes on its live
    session (:func:`_settle_idle_chat`); while a turn holds or has reserved the chat,
    the Kiro account check, and a refusal where that turn's settle or the next one
    would reset the session (:func:`_busy_chat_session_stale`). A teardown still owed
    that would stop the session is a refusal (:func:`_owed_teardown_stops_launch`), a
    model pick that turn's end lands included.

    A chat whose turn runs, or whose process is up while it is idle, has a live
    session, read without a claim as the KAS local commands read it; a background
    start already in flight is awaited first, as a turn's claim joins it; one still
    held for the boot's MCP apply is cancelled instead, as a turn does not wait for it.
    Otherwise the route claims the session itself (:func:`_claim_chat_session`),
    unless a turn would first wait or set something up (:func:`_launch_start_refused`).
    None when no session can be had.
    """
    from kiro_crew.dashboard.chat_runner import (
        _retire_sessions_on_identity_change,
        eager_spawn_is_starting,
        slot_switch_session_lock,
    )
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.dashboard.kas_local_commands import _inspect_live_provider
    from kiro_crew.mcp_gateway.live_manager import boot_apply_pending

    key = effective_session_key(slot)
    async with slot_switch_session_lock(key):
        if slot.running:
            await _retire_sessions_on_identity_change(state)
            if await _busy_chat_session_stale(state, slot, key):
                return None
        elif not await _settle_idle_chat(state, slot, key):
            return None
        if _owed_teardown_stops_launch(state, slot, key):
            return None
        provider = await _inspect_live_provider(state, key)
        if provider is not None:
            return provider
        start = getattr(slot, "_eager_spawn_task", None)
        if (
            start is not None
            and not start.done()
            and not eager_spawn_is_starting(start)
            and boot_apply_pending()
        ):
            # Parked until the boot's MCP apply lands, up to minutes: a person's
            # launch does not wait for it. Its claim below starts the session.
            start.cancel()
            await asyncio.gather(start, return_exceptions=True)
        if start is not None and not start.done():
            try:
                await asyncio.shield(start)
            except asyncio.CancelledError:
                if not start.cancelled():
                    raise  # this request was cancelled, not the start
            provider = await _inspect_live_provider(state, key)
            if provider is not None:
                return provider
        if await _launch_start_refused(slot, key):
            return None
        return await _claim_chat_session(request, state, slot, key)


async def api_kas_run_start(request: web.Request) -> web.Response:
    """POST /api/workflows/kas/runs with {slot, source, inputs?, runLabel?, model?, effort?}.

    ``slot`` is the chat that parents the run; its project is the run's
    project. The run starts at once on that chat's live Kiro Agent session
    (:func:`_live_chat_provider`), with the session as its parent, and the chat
    gets the Started row. Answers 200 with the run's id and row; 409
    ``crew_paused`` for a chat Pause all holds, and the router's 409 when no
    session comes up, the session is not on Kiro Agent, a bound is passed or
    Kiro Agent refuses.
    """
    refusal = await _refusal(request, "workflow.kas.start")
    if refusal is not None:
        return refusal
    body = await _body(request)
    if body is None:
        return _error("a JSON object body is required", "invalid_body", 400)
    slot_key = body.get("slot")
    state = request.app.get("state")
    from kiro_crew.dashboard.slot_ownership import hold_for_chats

    if (held := await hold_for_chats(request, slot_key)) is not None:
        return held
    slot = state.get_slot(slot_key) if state is not None and isinstance(slot_key, str) else None
    if slot is None:
        return _error("slot must name an open chat", "invalid_slot", 400)
    from kiro_crew.dashboard.crewmate_worktree_scope import settle_worker_project

    # Read ahead of the chat's next turn: a Bot worker's close may have moved or
    # removed the folder its project names.
    if not await settle_worker_project(state, slot):
        return _error("slot must name an open chat", "invalid_slot", 400)
    if state.get_slot(slot_key) is not slot:
        return _error("slot must name an open chat", "invalid_slot", 400)
    slot_project = slot.project or ""
    cwd = await asyncio.to_thread(_project_dir, slot_project, server_held=slot_project)
    if cwd is None:
        return _error("the chat must have a project directory", "invalid_cwd", 400)
    source = body.get("source")
    if not isinstance(source, str) or not source.strip():
        return _error("source is required", "invalid_source", 400)
    inputs = _inputs(body.get("inputs"))
    if inputs is None:
        return _error("inputs must be an object of strings", "invalid_inputs", 400)
    run_label = _run_label(body.get("runLabel"))
    options = _launch_options(body)
    if isinstance(options, web.Response):
        return options
    from kiro_crew.dashboard.chat_runner import (
        _kas_step_identity_reader,
        _kas_step_mode_reader,
        _kas_turn_channel_reader,
    )
    from kiro_crew.dashboard.state import load_window_off_loop
    from kiro_crew.kas_record_retirement import mark_holds_engine_state
    from kiro_crew.kas_workflows.router import KasWorkflowError, get_router, session_binding

    paused = _paused_refusal(slot)
    if paused is not None:
        return paused
    # The Started row is written to the chat's transcript window, which a chat
    # restored at gateway start has not read yet: off the loop first, as
    # _send_reconnect does. The chat must still be open after the await.
    await load_window_off_loop(slot)
    if state.get_slot(slot_key) is not slot:
        return _error("slot must name an open chat", "invalid_slot", 400)
    router = get_router()
    from kiro_crew.dashboard.chat_runner import _bg_compact_launch_hold
    from kiro_crew.dashboard.chat_utils import effective_session_key

    # From the settle to the run's registration, no background compaction switch
    # discards the session this run starts under (the router's hold then takes over).
    with _bg_compact_launch_hold(effective_session_key(slot)):
        try:
            provider = await _live_chat_provider(request, state, slot)
        except Exception as exc:  # noqa: BLE001
            return _router_error(exc)
        # The chat can be closed while its session comes up, after its close removed
        # nothing yet registered; a session the route's own claim created is removed.
        if state.get_slot(slot_key) is not slot:
            return _error("slot must name an open chat", "invalid_slot", 400)
        # Bringing a cold chat's session up takes seconds: a Pause all pressed
        # meanwhile holds the chat before its run would start.
        paused = _paused_refusal(slot)
        if paused is not None:
            return paused
        try:
            if provider is None:
                raise KasWorkflowError(_NO_SESSION_TO_START)
            binding = session_binding(provider)
            if binding is None:
                raise KasWorkflowError(_NOT_ON_KIRO_AGENT)
            launch = router.launch_request(
                cwd,
                source.strip(),
                inputs,
                run_label=run_label,
                model=options.get("model"),
                effort=options.get("effort"),
            )
            router.note_chat_session(
                slot.key,
                provider,
                _kas_step_mode_reader(state, slot),
                identity=_kas_step_identity_reader(slot),
                turn_channel=_kas_turn_channel_reader(slot),
            )
            # The run is the session's engine state even where nobody typed, so a
            # teardown keeps the record of the run's parent; set before it goes out.
            mark_holds_engine_state(provider)
            owners = _keeps_its_mode(request)
            not_noted = await _noted(request, slot_key=slot.key)
            if not_noted is not None:
                return not_noted
            # The note waited on a save: a close or a Pause all meanwhile holds the run.
            if state.get_slot(slot_key) is not slot:
                return _error("slot must name an open chat", "invalid_slot", 400)
            paused = _paused_refusal(slot)
            if paused is not None:
                return paused
            row = await router.start_in_session(*binding, launch, owners=owners)
        except Exception as exc:  # noqa: BLE001
            return _router_error(exc)
    workflow_id = row.get("workflowId")
    name = _redact_obj(str(row.get("name") or launch.source))
    slot.append(
        "assistant",
        f"Started workflow **{name}** (run `{workflow_id}`). When a step needs your approval, "
        "the request appears in this chat. Kiro Agent posts a summary here when the run ends.",
        "msg msg-a",
    )
    state.push_slots_update()
    _audit_authorization(request, "workflow.kas.start", "allowed")
    return web.json_response({"slot": slot.key, "workflowId": workflow_id, "run": _redact_obj(row)})


async def api_kas_run_get(request: web.Request) -> web.Response:
    """GET /api/workflows/kas/runs/{workflow_id} — one run with its approvals."""
    refusal = await _refusal(request, "workflow.kas.run")
    if refusal is not None:
        return refusal
    from kiro_crew.kas_workflows.router import get_router

    try:
        row = get_router().run(request.match_info["workflow_id"])
    except Exception as exc:  # noqa: BLE001
        return _router_error(exc)
    return web.json_response(_redact_obj(row))


async def api_kas_slot_runs(request: web.Request) -> web.Response:
    """GET /api/workflows/kas/slots/{slot}/runs — one chat's runs, reloaded after a restart.

    An app gets only the approvals and questions of this chat's runs.
    """
    slot_key = request.match_info["slot"]
    refusal = await _refusal(request, "workflow.kas.slot_runs", app_chat=slot_key)
    if refusal is not None:
        return refusal
    from kiro_crew.kas_workflows.router import get_router

    router = get_router()
    try:
        runs = await router.chat_runs(slot_key)
    except Exception as exc:  # noqa: BLE001
        return _router_error(exc)
    approvals = router.approvals()
    questions = router.questions()
    if request.get("app"):
        approvals = [a for a in approvals if router.slot_of(a["workflowId"]) == slot_key]
        questions = [q for q in questions if router.slot_of(q["workflowId"]) == slot_key]
    return web.json_response(
        _redact_obj(
            {
                "runs": runs,
                "approvals": approvals,
                "questions": questions,
                "revision": router.revision,
            }
        )
    )


async def api_kas_step_transcript(request: web.Request) -> web.Response:
    """GET /api/workflows/kas/runs/{workflow_id}/steps/{node_id}/transcript — a step's chat.

    Serves the router's kept copy of the step's conversation
    (:meth:`KasWorkflowRouter.step_transcript`, folded from the frames the step's
    Kiro Agent process sends); no session file is read. ``?path=`` (the node's
    runtime path) picks one iteration of a loop's step.
    """
    refusal = await _refusal(request, "workflow.kas.step_transcript")
    if refusal is not None:
        return refusal
    from kiro_crew.kas_workflows.router import StepNotStarted, get_router

    path = (request.query.get("path") or "")[:2000] or None
    try:
        body = await get_router().step_transcript(
            request.match_info["workflow_id"], request.match_info["node_id"], path
        )
    except StepNotStarted as exc:
        return _error(str(_redact_obj(str(exc))), "step_unknown", 404)
    except Exception as exc:  # noqa: BLE001
        return _router_error(exc)
    # Like every other KAS read: the transcript builder redacts its text fields,
    # but names, kinds and session metadata ride through raw, so the whole body
    # takes the same recursive key-and-value pass (off the loop: it can be big).
    return await _json_response_off_loop(body)


async def api_kas_run_control(request: web.Request) -> web.Response:
    """POST /api/workflows/kas/runs/{workflow_id}/{action} — pause|resume|cancel|delete.

    An app may resume or cancel a run of a chat it owns.
    """
    action = request.match_info["action"]
    workflow_id = request.match_info["workflow_id"]
    app_chat = ""
    if request.get("app") and action in _APP_CONTROLS:
        app_chat = await _chat_of_run(workflow_id)
    refusal = await _refusal(request, "workflow.kas.control", app_chat=app_chat)
    if refusal is not None:
        return refusal
    from kiro_crew.kas_workflows.router import CONTROL_METHODS, get_router

    if action not in CONTROL_METHODS:
        return _error("unknown action", "invalid_action", 400)
    body = await _body(request) or {}
    reason = body.get("reason") if isinstance(body.get("reason"), str) else None
    router = get_router()
    not_noted = await _noted(request, workflow_id)
    if not_noted is not None:
        if action == "resume" or not_noted.status != 503:
            return not_noted
        # Stopping work carries no words once its reason is dropped: a teammate can
        # still stop a run whose chat is closed.
        reason = None
    try:
        await router.control(workflow_id, action, reason, owners=_keeps_its_mode(request))
    except Exception as exc:  # noqa: BLE001
        return _router_error(exc)
    _audit_authorization(request, f"workflow.kas.{action}", "allowed")
    return web.json_response(
        _redact_obj({"workflowId": workflow_id, "row": router.run_row(workflow_id)})
    )


async def api_kas_step_reply(request: web.Request) -> web.Response:
    """POST /api/workflows/kas/runs/{workflow_id}/steps/{node_id}/reply — {text, path?}.

    Sends the person's reply to a step parked for their next message.
    """
    refusal = await _refusal(request, "workflow.kas.step_reply")
    if refusal is not None:
        return refusal
    body = await _body(request) or {}
    text = body.get("text")
    if not isinstance(text, str):
        return _error("text is required", "invalid_reply", 400)
    raw_path = body.get("path")
    path = raw_path[:2000] if isinstance(raw_path, str) and raw_path else None
    from kiro_crew.kas_workflows.router import StepNotStarted, get_router

    workflow_id = request.match_info["workflow_id"]
    not_noted = await _noted(request, workflow_id)
    if not_noted is not None:
        return not_noted
    try:
        await get_router().reply_to_step(
            workflow_id,
            request.match_info["node_id"],
            path,
            text,
            owners=_keeps_its_mode(request),
        )
    except StepNotStarted as exc:
        return _error(str(_redact_obj(str(exc))), "step_unknown", 404)
    except Exception as exc:  # noqa: BLE001
        return _router_error(exc)
    _audit_authorization(request, "workflow.kas.step_reply", "allowed")
    return web.json_response({"sent": True})


#: The longest model id or effort level the model route takes; Kiro Agent's are short.
_MAX_MODEL_FIELD_CHARS = 200


async def api_kas_step_model(request: web.Request) -> web.Response:
    """POST /api/workflows/kas/runs/{workflow_id}/steps/{node_id}/model — {model?, effort?, path?}.

    Changes the model or the effort level a running or parked step's next turn
    runs on (:meth:`KasWorkflowRouter.set_step_model`); an empty ``effort`` picks
    the model's own default level. Answers the values now in force.
    """
    refusal = await _refusal(request, "workflow.kas.step_model")
    if refusal is not None:
        return refusal
    body = await _body(request) or {}
    model = body.get("model")
    effort = body.get("effort")
    if model is not None and (not isinstance(model, str) or not model.strip()):
        return _error("model must be a model id", "invalid_model", 400)
    if effort is not None and not isinstance(effort, str):
        return _error("effort must be an effort level", "invalid_model", 400)
    if model is None and effort is None:
        return _error("model or effort is required", "invalid_model", 400)
    if len(model or "") > _MAX_MODEL_FIELD_CHARS or len(effort or "") > _MAX_MODEL_FIELD_CHARS:
        return _error("model or effort is too long", "invalid_model", 400)
    raw_path = body.get("path")
    path = raw_path[:2000] if isinstance(raw_path, str) and raw_path else None
    from kiro_crew.kas_workflows.router import StepNotStarted, get_router

    workflow_id = request.match_info["workflow_id"]
    try:
        answer = await get_router().set_step_model(
            workflow_id,
            request.match_info["node_id"],
            path,
            model=model.strip() if model is not None else None,
            effort=effort.strip() if effort is not None else None,
        )
    except StepNotStarted as exc:
        return _error(str(_redact_obj(str(exc))), "step_unknown", 404)
    except Exception as exc:  # noqa: BLE001
        return _router_error(exc)
    _audit_authorization(request, "workflow.kas.step_model", "allowed")
    return web.json_response(_redact_obj(answer))


async def api_kas_approval_answer(request: web.Request) -> web.Response:
    """POST /api/workflows/kas/approvals/{key} — {optionId}: answer a step's prompt.

    An app holding the ``sessionApproval`` grant may allow or reject once a step's
    request in a chat it owns; never a plan, and its answer keeps no standing grant.
    """
    from kiro_crew.kas_workflows.router import built_router

    request_app = str(request.get("app") or "")
    router = built_router() if request_app else None
    held = router._pending.get(request.match_info["key"]) if router is not None else None
    app_chat = await _chat_of_run(held.workflow_id) if held is not None and not held.is_plan else ""
    refusal = await _refusal(request, "workflow.kas.approve", app_chat=app_chat)
    if refusal is not None:
        return refusal
    body = await _body(request)
    option_id = body.get("optionId") if body else None
    if not isinstance(option_id, str) or not option_id:
        return _error("optionId is required", "invalid_option", 400)
    if request_app and held is not None:
        refused = await _app_answer_refusal(request, request_app, app_chat, held, option_id)
        if refused is not None:
            return refused
    from kiro_crew.dashboard.deny_override import teammate_access_ended, teammate_still_acting
    from kiro_crew.dashboard.session_approvals import owners_press
    from kiro_crew.kas_workflows.router import get_router

    still = _teammate_fence(request)
    try:
        standing = False if request_app else owners_press(request, teammates=True)
        await get_router().answer(
            request.match_info["key"], option_id, standing=standing, still=still
        )
    except Exception as exc:  # noqa: BLE001
        if not teammate_still_acting(request):
            return teammate_access_ended()
        return _router_error(exc)
    _audit_authorization(request, "workflow.kas.approve", f"answered:{option_id[:64]}")
    return web.json_response({"answered": True})


async def _app_answer_refusal(
    request: web.Request, request_app: str, chat: str, held: Any, option_id: str
) -> web.Response | None:
    """The checks an app's answer to *held* meets once its body has arrived: None to answer.

    The live ``sessionApproval`` grant, the chat still the app's own, and an option
    that covers this one call.
    """
    from kiro_crew.dashboard.session_approval_refusal import session_approval_refusal
    from kiro_crew.dashboard.slot_ownership import deny_app_session_control, session_grant

    operation = "workflow.kas.approve"
    if not await session_grant(request, request_app, fresh=True):
        error = "session approval permission not granted"
        _audit_authorization(request, operation, "denied", error=error)
        return await session_approval_refusal(request_app)
    state = request.app.get("state")
    slot = state.get_slot(chat) if state is not None else None
    denied = await deny_app_session_control(request, request_app, slot, chat, operation)
    if denied is not None:
        return denied
    kinds = {o.get("optionId"): o.get("kind") for o in held.options}
    if kinds.get(option_id) not in _APP_ANSWER_KINDS:
        error = "an app may only allow or reject this one call"
        _audit_authorization(request, operation, "denied", error=error)
        return _error(error, "app_answers_once_only", 403)
    return None


async def api_kas_slot_reconnect(request: web.Request) -> web.Response:
    """POST /api/workflows/kas/slots/{slot}/reconnect — re-attach a chat's runs now.

    Sends the chat a reconnect turn, which loads its unfinished runs on the
    chat's live Kiro Agent process and resumes any a restart interrupted.
    Resets the automatic-reconnect try count for that chat. A chat Pause all
    holds is refused with the send's paused-crew answer, so no turn waits
    behind the pause and the try count stays as it was.
    """
    refusal = await _refusal(request, "workflow.kas.reconnect")
    if refusal is not None:
        return refusal
    from kiro_crew.kas_workflows.router import get_router

    state = request.app.get("state")
    slot_key = request.match_info["slot"]
    slot = state.get_slot(slot_key) if state is not None else None
    paused = _paused_refusal(slot) if slot is not None else None
    if paused is not None:
        return paused
    router = get_router()
    router.reset_reconnect_tries(slot_key)
    if not await _send_reconnect(state, router, slot_key):
        return _error("slot must name an open chat", "invalid_slot", 400)
    _audit_authorization(request, "workflow.kas.reconnect", "allowed")
    return web.json_response({"slot": slot_key}, status=202)


def _body_path(body: dict[str, Any]) -> str | None:
    raw = body.get("path")
    if not isinstance(raw, str):
        return None
    return raw.strip("/")[:2000] or None


def _body_reason(body: dict[str, Any]) -> str | None:
    raw = body.get("reason")
    return raw if isinstance(raw, str) and raw.strip() else None


def _row_response(router: Any, workflow_id: str, **extra: Any) -> web.Response:
    return web.json_response(
        _redact_obj({"workflowId": workflow_id, "row": router.run_row(workflow_id), **extra})
    )


async def api_kas_run_retry(request: web.Request) -> web.Response:
    """POST /api/workflows/kas/runs/{workflow_id}/retry — {nodeId?, path?}.

    Retries every failed/aborted step of a finished run, or the one named
    (KAS ``_kiro/workflow/retry``).
    """
    refusal = await _refusal(request, "workflow.kas.retry")
    if refusal is not None:
        return refusal
    body = await _body(request) or {}
    raw_node = body.get("nodeId")
    if raw_node is not None and (not isinstance(raw_node, str) or not raw_node):
        return _error("nodeId must be a step id", "invalid_node", 400)
    from kiro_crew.kas_workflows.router import get_router

    workflow_id = request.match_info["workflow_id"]
    router = get_router()
    not_noted = await _noted(request, workflow_id)
    if not_noted is not None:
        return not_noted
    try:
        retried = await router.retry(
            workflow_id, raw_node, _body_path(body), owners=_keeps_its_mode(request)
        )
    except Exception as exc:  # noqa: BLE001
        return _router_error(exc)
    _audit_authorization(request, "workflow.kas.retry", "allowed")
    return _row_response(router, workflow_id, retriedNodeIds=retried)


async def api_kas_run_restart(request: web.Request) -> web.Response:
    """POST /api/workflows/kas/runs/{workflow_id}/restart — run a finished run again.

    KAS ``_kiro/workflow/invoke`` on a terminal run resets every step and starts
    from scratch.
    """
    refusal = await _refusal(request, "workflow.kas.restart")
    if refusal is not None:
        return refusal
    from kiro_crew.kas_workflows.router import get_router

    workflow_id = request.match_info["workflow_id"]
    router = get_router()
    not_noted = await _noted(request, workflow_id)
    if not_noted is not None:
        return not_noted
    try:
        await router.restart(workflow_id, owners=_keeps_its_mode(request))
    except Exception as exc:  # noqa: BLE001
        return _router_error(exc)
    _audit_authorization(request, "workflow.kas.restart", "allowed")
    return _row_response(router, workflow_id)


async def api_kas_step_grant(request: web.Request) -> web.Response:
    """POST /api/workflows/kas/runs/{workflow_id}/steps/{node_id}/grant — {iterations, path?}.

    Grants an exhausted loop more passes (KAS ``_kiro/workflow/resume`` with
    ``extendRepeat``); done iterations are kept and KAS caps the total.
    """
    refusal = await _refusal(request, "workflow.kas.grant")
    if refusal is not None:
        return refusal
    body = await _body(request) or {}
    iterations = body.get("iterations")
    from kiro_crew.kas_workflows import wire

    if (
        isinstance(iterations, bool)
        or not isinstance(iterations, int)
        or not 1 <= iterations <= wire.MAX_REPEAT_ITERATIONS
    ):
        return _error(
            f"iterations must be a whole number from 1 to {wire.MAX_REPEAT_ITERATIONS}",
            "invalid_iterations",
            400,
        )
    from kiro_crew.kas_workflows.router import get_router

    workflow_id = request.match_info["workflow_id"]
    router = get_router()
    not_noted = await _noted(request, workflow_id)
    if not_noted is not None:
        return not_noted
    try:
        await router.grant(
            workflow_id,
            request.match_info["node_id"],
            iterations,
            _body_reason(body),
            owners=_keeps_its_mode(request),
        )
    except Exception as exc:  # noqa: BLE001
        return _router_error(exc)
    _audit_authorization(request, "workflow.kas.grant", f"allowed:{iterations}")
    return _row_response(router, workflow_id)


async def api_kas_step_complete(request: web.Request) -> web.Response:
    """POST /api/workflows/kas/runs/{workflow_id}/steps/{node_id}/complete — {status, reason?, path?}.

    Ends a paused step as ``completed`` or ``failed``, or ends the loop the run
    is parked on at its limit and continues (``completed`` only). KAS
    ``_kiro/workflow/update`` ``update_status`` with ``nodeId``.
    """
    refusal = await _refusal(request, "workflow.kas.complete")
    if refusal is not None:
        return refusal
    body = await _body(request) or {}
    status = body.get("status")
    if status not in ("completed", "failed"):
        return _error("status must be completed or failed", "invalid_status", 400)
    from kiro_crew.kas_workflows.router import get_router

    workflow_id = request.match_info["workflow_id"]
    router = get_router()
    not_noted = await _noted(request, workflow_id)
    if not_noted is not None:
        return not_noted
    try:
        message = await router.end_step(
            workflow_id,
            request.match_info["node_id"],
            status,
            _body_reason(body),
            _body_path(body),
            owners=_keeps_its_mode(request),
        )
    except Exception as exc:  # noqa: BLE001
        return _router_error(exc)
    _audit_authorization(request, "workflow.kas.complete", f"allowed:{status}")
    return _row_response(router, workflow_id, message=message)


async def api_kas_step_cancel(request: web.Request) -> web.Response:
    """POST /api/workflows/kas/runs/{workflow_id}/steps/{node_id}/cancel — {path?}.

    Stops one running step (``session/cancel`` on its session); parallel
    siblings keep running and the stopped step can be resumed.
    """
    refusal = await _refusal(request, "workflow.kas.step_cancel")
    if refusal is not None:
        return refusal
    body = await _body(request) or {}
    from kiro_crew.kas_workflows.router import StepNotStarted, get_router

    workflow_id = request.match_info["workflow_id"]
    router = get_router()
    try:
        await router.cancel_step(workflow_id, request.match_info["node_id"], _body_path(body))
    except StepNotStarted as exc:
        return _error(str(_redact_obj(str(exc))), "step_unknown", 404)
    except Exception as exc:  # noqa: BLE001
        return _router_error(exc)
    _audit_authorization(request, "workflow.kas.step_cancel", "allowed")
    return _row_response(router, workflow_id)


#: Most answers one question card may carry, and the longest answer.
_MAX_ANSWERS = 16
_MAX_ANSWER_CHARS = 2000


def _answers(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not raw or len(raw) > _MAX_ANSWERS:
        return None
    out: dict[str, Any] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key:
            return None
        values = value if isinstance(value, list) else [value]
        if not values or len(values) > _MAX_ANSWERS:
            return None
        if not all(isinstance(v, str) and 0 < len(v) <= _MAX_ANSWER_CHARS for v in values):
            return None
        out[key] = value
    return out


async def api_kas_question_answer(request: web.Request) -> web.Response:
    """POST /api/workflows/kas/questions/{key} — {answers: {id: str|[str]}} or {dismiss: true}.

    Answers a step's question (its ``user_input`` tool) with one of the offered
    answers, or dismisses it so the step goes on without one. A question is
    never answered by a chat's approval mode. An app may answer a question of a run
    of a chat it owns.
    """
    app_chat = ""
    if request.get("app"):
        from kiro_crew.kas_workflows.router import built_router

        router = built_router()
        waiting = router._questions.get(request.match_info["key"]) if router is not None else None
        app_chat = await _chat_of_run(waiting.workflow_id or "") if waiting is not None else ""
    refusal = await _refusal(request, "workflow.kas.question", app_chat=app_chat)
    if refusal is not None:
        return refusal
    body = await _body(request)
    if body is None:
        return _error("a JSON object body is required", "invalid_body", 400)
    dismiss = body.get("dismiss") is True
    answers = None if dismiss else _answers(body.get("answers"))
    if not dismiss and answers is None:
        return _error("answers must map a question id to its answer", "invalid_answers", 400)
    from kiro_crew.kas_workflows.router import get_router

    asked = get_router()._questions.get(request.match_info["key"])
    # No question waits under the key: the router answers that, and nothing is noted.
    not_noted = await _noted(request, asked.workflow_id or "") if asked is not None else None
    if not_noted is not None:
        return not_noted
    from kiro_crew.dashboard.deny_override import teammate_access_ended, teammate_still_acting

    try:
        await get_router().answer_question(
            request.match_info["key"],
            answers,
            dismiss=dismiss,
            owners=_keeps_its_mode(request),
            still=_teammate_fence(request),
        )
    except Exception as exc:  # noqa: BLE001
        if not teammate_still_acting(request):
            return teammate_access_ended()
        return _router_error(exc)
    _audit_authorization(request, "workflow.kas.question", "dismissed" if dismiss else "answered")
    return web.json_response({"answered": not dismiss, "dismissed": dismiss})
