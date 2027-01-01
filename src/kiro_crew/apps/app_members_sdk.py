"""``ctx.members``: the Bots an app creates, runs and retires, only its own.

The owner's ruling D6 (option A, "write only its own share") lets an app create and
retire Bots of its own, declared in its manifest and shown at install. This seam (App Kit
level 36) is that shape, on the owners the dashboard's Bots already run through:

* It is a declared capability: ``permissions.members`` as the literal ``true``, shown at
  the trust prompt, before a store install and in the CLI's install summary.
  ``ctx.members`` is ``None`` without it.
* It is checked by the host on every call: the live manifest must still declare it, the
  owner must have approved it (an install approves what its trust prompt listed; an
  update that adds it waits, ``members_grant``), and the owner's enable must stand, read
  from the sandbox-sealed marker (``host_exec_grants.host_exec_granted``), never from
  ``installed.json``.
* It reaches only the app's own Bots. A Bot is the app's own while its roster record
  names the app as its ``source``: the host writes that value when the app creates the
  Bot, under the name the gateway gave the app's context, and ``config.json`` is
  read-only in every sandbox mode, so no agent writes it. A Bot a person made and
  another app's Bot are refused, and so is every Bot while the roster cannot be read
  whole. An app named like a source core itself writes (``kirocrew`` ...) reaches none.
* :meth:`AppMembersSDK.create` makes a Bot as the dashboard's create makes one: the
  create route's name rules and keying, the Bot's own file written before its binding
  is published (``mate_config.write_mate_config``) and the binding named after the Bot,
  a private memory store and workspace, and the one locked publish. So the Bot runs the
  conductor and its worker as every Bot does, and the startup crewmate move treats it as
  any Bot on its own file. With ``agent`` (level 63), one of the app's own agents, the
  Bot is then given that agent's abilities as the Bot editor's Add abilities gives them
  (``app_members_agent``), or is not kept.
* :meth:`AppMembersSDK.run` runs one turn of the Bot's work for the app, on a session of
  the app's own keyed under the Bot's thread (``members.member_app_turn_session_key``),
  never the thread the person shares with the Bot, so the turn inherits none of that
  thread's approvals and the crew delete's thread teardown still ends it. It runs on the
  Bot's worker, as the Bot's scheduled turn does, with every tool that starts or
  schedules other work left out of its spec (``mate_worker_app_turns``), through the
  ``ctx.turns`` turn: the spawn ceiling, the hook gate under the app, judged under the
  Bot's name and the agent it runs with the stricter verdict holding, the owner's
  approval prompt and Crew admission.
* :meth:`AppMembersSDK.retire` deletes one through the dashboard delete's own steps
  (``_delete_crew_member``), armed with the Bot's ``member_id``, source and store re-read
  under its lock, with every teardown step that delete runs.

Every refusal raises :class:`AppMemberRefused` with a code and writes one Security Event
Log ``denied`` row under ``app:<name>``; a call that completes writes an ``allowed`` row,
and a create or retire that broke part way a ``failed`` row. No method takes an app name.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from kiro_crew.apps import flag_grant
from kiro_crew.apps.agent_turn_sdk import DEFAULT_CANCEL_ACK_SECS, AgentTurnSDK
from kiro_crew.apps.app_redaction import masks_errors
from kiro_crew.loop_lock import LoopBoundLock

logger = logging.getLogger(__name__)

#: The manifest key under ``permissions`` that declares this capability.
PERMISSION = "members"

#: The live manifest does not declare ``permissions.members``.
NOT_DECLARED = flag_grant.NOT_DECLARED
#: An update or a re-registration added the grant, and the owner has not approved it.
NOT_APPROVED = flag_grant.NOT_APPROVED
#: The owner's enable marker is absent, or the grant cannot be read.
NOT_ENABLED = flag_grant.NOT_ENABLED
#: The app's name is a ``source`` core writes on a person's Bot, so no Bot is its own.
RESERVED_NAME = "reserved_name"
#: The roster (``config.json``'s Bots or memory stores) could not be read whole.
ROSTER_UNREADABLE = "roster_unreadable"
#: A Bot name the create route would refuse.
INVALID_NAME = "invalid_name"
#: Another Bot already has the name, or shows it.
NAME_TAKEN = "name_taken"
#: The Bot's key would be an agent's name (a user-level agent's, or the Bot template's).
NAME_IS_AN_AGENT = "name_is_an_agent"
#: A description the Bot description rule (``members.clean_description``) refuses.
INVALID_DESCRIPTION = "invalid_description"
#: The app already owns :data:`MAX_OWNED_MEMBERS` Bots.
TOO_MANY_MEMBERS = "too_many_members"
#: A member id the member id rule (``members.validate_slug``) refuses.
INVALID_MEMBER = "invalid_member"
#: The Bot is not the app's own: a person's, another app's, or not one Bot.
NOT_OWNED = "not_owned"
#: The Bot changed while it was being retired: renamed, or re-made under its name.
MEMBER_CHANGED = "member_changed"
#: The Bot is the default agent, which the owner must change first.
MEMBER_IS_DEFAULT = "member_is_default"
#: The Bot's private store, its thread key or its execution could not be resolved.
MEMBER_UNAVAILABLE = "member_unavailable"
#: The Bot's worker runs on a harness that cannot hold a turn's switch-offs.
HARNESS_UNSUPPORTED = "harness_unsupported"
#: The session held for the turn is not the Bot's worker bound for this app.
SESSION_NOT_MEMBER = "session_not_member"
#: The turn's text is not a string.
INVALID_TEXT = "invalid_text"
#: Provisioning, publishing or deleting the Bot failed part way (a ``failed`` row).
WRITE_FAILED = "write_failed"
#: The ``agent`` a create names is not one of the app's own agents.
NOT_OWN_AGENT = "not_own_agent"
#: The Bot's worker cannot carry the agent's abilities as Add abilities would add them,
#: or the add would grant anything; the Bot made for it is not kept.
AGENT_UNCARRIED = "agent_uncarried"

#: Most Bots one app may own at a time. A proposal, to be confirmed.
MAX_OWNED_MEMBERS = 64

#: Degraded config sections that leave the Bots or their stores unknown.
_ROSTER_SECTIONS = frozenset({"*", "agents", "memory_stores", "memory"})


class AppMemberRefused(PermissionError):
    """A ``ctx.members`` call the host refused or could not complete; ``code`` says why."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


@dataclass(frozen=True)
class AppMember:
    """One of the app's own Bots.

    ``member_id`` is its immutable identity, what :meth:`AppMembersSDK.retire` takes.
    ``name`` is its roster key, which the owner may rename; ``display_name`` the label it
    shows when it differs from the key.
    """

    member_id: str
    name: str
    display_name: str
    description: str


class MemberTurnReply(str):
    """A Bot turn's reply text, which also carries the turn's id and what it cost.

    It is a ``str``, so a caller that treats the reply as text keeps working, and it
    copies with both attributes. ``response_id`` (``resp_`` and 32 hex
    digits) is carried in the ``allowed`` Security Event Log row written as the turn
    opens. ``usage`` is the Crew API ``Usage`` object, holding only the fields the
    engine reported, plus ``cost_usd`` when it reported a dollar cost, or ``None`` when
    it reported none of them.
    """

    response_id: str
    usage: dict[str, int | float] | None

    def __new__(
        cls, text: str = "", *, response_id: str = "", usage: dict[str, int | float] | None = None
    ) -> "MemberTurnReply":
        reply = super().__new__(cls, text)
        reply.response_id = response_id
        reply.usage = usage
        return reply

    def __getnewargs_ex__(self) -> tuple[tuple[str], dict[str, Any]]:
        return (str(self),), {"response_id": self.response_id, "usage": self.usage}


def _usage_of(usage: Any) -> dict[str, int | float] | None:
    """The Crew API ``Usage`` object for a ``TurnUsage`` (``llm_helpers.crew_api_usage``),
    plus ``cost_usd`` (not in that object) when the engine reported a good dollar cost
    (``llm_helpers.good_amount``); ``None`` when it holds none of it. A bad cost is left
    out on its own.
    """
    from kiro_crew.llm_helpers import crew_api_usage, good_amount

    shaped = crew_api_usage(usage) or {}
    cost_usd = getattr(usage, "cost_usd", None)
    if good_amount(cost_usd):
        shaped["cost_usd"] = cost_usd
    return shaped or None


def _audit(app_name: str, operation: str, outcome: str, *, resources: str, error: str) -> None:
    """One row for one decision, the app as the caller. Best effort, as admission's is."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=f"app:{app_name}",
            operation=operation,
            outcome=outcome,
            source="app_context",
            resources=resources,
            error=error,
        )
    except Exception:  # noqa: BLE001 - the decision stands whether or not it is logged
        logger.debug("app members audit failed", exc_info=True)


def _core_sources() -> frozenset[str]:
    """The ``source`` values core writes on a Bot: the roster's vocabulary and ``aim``."""
    # Through the members facade, the one door outside its family (its owners are private).
    from kiro_crew.dashboard.handlers.members import (
        _SOURCE_BUILTIN,
        _SOURCE_KIROCREW,
        _SOURCE_PACKAGE,
    )

    # ``aim`` is the legacy package spelling the roster still reads as ``package``.
    return frozenset({_SOURCE_KIROCREW, _SOURCE_BUILTIN, _SOURCE_PACKAGE, "aim"})


def grant_refusal(app_name: str) -> str:
    """Why *app_name* may not use ``ctx.members`` now, or ``""``. Blocking; fails closed.

    An app named like a core source never holds the grant: every Bot a person makes
    names that source. Otherwise the flag grant's one reading (``members_grant.MEMBERS``,
    ``flag_grant.FlagGrant.refusal``): the live manifest first, then the owner's
    approval of it (an install approves what its trust prompt listed, an update that
    adds the grant waits for the owner), then the owner's sealed enable marker.
    """
    try:
        if app_name in _core_sources():
            return RESERVED_NAME
    except Exception:  # noqa: BLE001 - an unreadable grant is no grant
        # A constant line: the caller's denial row names the app and the refusal.
        logger.warning("an app's members grant could not be read; every call is refused")
        return NOT_ENABLED
    from kiro_crew.apps.members_grant import MEMBERS

    return MEMBERS.refusal(app_name)


def _load_roster() -> Any:
    """The config the roster is read from, or :data:`ROSTER_UNREADABLE`. Blocking.

    A ``config.json`` that does not parse loads defaults with an empty roster, so a
    load the loader marked degraded is refused rather than read as "no Bots".
    """
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        cfg = KiroCrewConfig.load()
    except Exception as exc:  # noqa: BLE001 - an unreadable roster names no Bot
        raise AppMemberRefused(ROSTER_UNREADABLE) from exc
    if set(cfg.degraded_sections) & _ROSTER_SECTIONS:
        raise AppMemberRefused(ROSTER_UNREADABLE)
    return cfg


def _own_rows(cfg: Any, app_name: str) -> list[tuple[str, Any]]:
    """``(name, record)`` of every Bot with an id whose roster record names the app."""
    return [
        (name, agent)
        for name, agent in cfg.agents.items()
        if getattr(agent, "source", "") == app_name and getattr(agent, "member_id", "")
    ]


def own_bot_labels(app_name: str) -> list[str] | None:
    """The app's own Bots as the owner knows them, in roster order, or None when the roster
    cannot be read. Blocking.

    Not judged by the grant: the owner reads it on the app's page while deciding what the
    grant allows. The rows are the ones each call reads (:func:`_own_rows`), so a Bot the
    app makes later is the app's own from its first turn.
    """
    try:
        if app_name in _core_sources():
            # It reaches no Bot (:func:`grant_refusal`).
            return []
        cfg = _load_roster()
    except Exception:  # noqa: BLE001 - what cannot be read is said, never shown as none
        logger.warning("an app's own Bots could not be read for its page")
        return None
    return [
        m.display_name or m.name for m in (_as_member(*row) for row in _own_rows(cfg, app_name))
    ]


def _as_member(name: str, agent: Any) -> AppMember:
    """*agent* as the app reads it: free text masked as the roster and ``/v1/crew/bots`` mask it."""
    from kiro_crew.dashboard.handlers.agents import _roster_mask

    return AppMember(
        member_id=agent.member_id,
        name=name,
        display_name=_roster_mask(getattr(agent, "display_name", "") or ""),
        description=_roster_mask(getattr(agent, "description", "") or ""),
    )


def _check_member_id(member_id: object) -> str:
    """*member_id* when the member id rule (``members.validate_slug``) holds for it."""
    from kiro_crew.members import MemberSlugError, validate_slug

    if isinstance(member_id, str):
        try:
            return validate_slug(member_id)
        except MemberSlugError:
            pass
    raise AppMemberRefused(INVALID_MEMBER)


def _owned_record(app_name: str, member_id: str) -> tuple[Any, str, Any]:
    """``(config, name, record)`` of the app's own Bot *member_id*. Blocking.

    The grant is read first. *name* is ``""`` when no Bot carries the id (the owner
    deleted it). Refuses :data:`NOT_OWNED` for a Bot whose record names another source,
    and for an id more than one record carries.
    """
    refused = grant_refusal(app_name)
    if refused:
        raise AppMemberRefused(refused)
    cfg = _load_roster()
    matches = [
        (name, agent)
        for name, agent in cfg.agents.items()
        if getattr(agent, "member_id", "") == member_id
    ]
    if not matches:
        return cfg, "", None
    if len(matches) != 1 or getattr(matches[0][1], "source", "") != app_name:
        raise AppMemberRefused(NOT_OWNED)
    return cfg, matches[0][0], matches[0][1]


def _name_refusal(name: object) -> str:
    """Why the create route would refuse the Bot name *name*, or ``""``. Blocking.

    Its two rules, by reference: the credential shape the roster would mask
    (``_name_would_be_masked``) and the display-name rule every roster surface applies
    (``members.validate_member_name``). A Windows device name is allowed, as on every
    door: the member id the allocation derives from it is kept off the device names, and
    the Bot's own file is named by ``mate_config_path``'s device rule.
    """
    from kiro_crew.dashboard.handlers.agents import _name_would_be_masked
    from kiro_crew.members import MemberNameError, validate_member_name

    if not isinstance(name, str) or not name:
        return INVALID_NAME
    if _name_would_be_masked(name):
        return INVALID_NAME
    try:
        validate_member_name(name)
    except MemberNameError:
        return INVALID_NAME
    return ""


def _create_blocking(app_name: str, name: str, description: str) -> AppMember:
    """Make the Bot as the dashboard's create makes one, the app as its source. Blocking.

    Run under the dashboard's config lock, as that create runs.
    """
    from kiro_crew.agent_files import is_mate_service_agent
    from kiro_crew.change_card_catalog_kinds import DEFAULT_CREWMATE_TEMPLATE
    from kiro_crew.config.sections import KiroCrewAgentConfig
    from kiro_crew.crew_avatar_seed import default_icon_avatar
    from kiro_crew.mate_config import (
        capture_mate_config,
        restore_mate_config,
        user_agent_named,
        write_mate_config,
    )
    from kiro_crew.member_memory_auth import require_member_memory_creation
    from kiro_crew.member_workspace import (
        AUTO_WORKSPACE,
        provision_member_workspace,
        retire_unpublished_workspace,
    )
    from kiro_crew.members import key_new_crew
    from kiro_crew.memory_stores import (
        MemberAlreadyExists,
        persist_member_config,
        provision_member_memory,
        retire_unpublished_allocation,
    )

    refused = grant_refusal(app_name) or _name_refusal(name)
    if refused:
        raise AppMemberRefused(refused)
    cfg = _load_roster()
    keyed = key_new_crew(name, "", cfg.agents)
    if keyed.taken:
        raise AppMemberRefused(NAME_TAKEN)
    key, label = keyed.key, keyed.display_name
    # The template the create starts from, as the dashboard's create names it.
    kiro_agent = DEFAULT_CREWMATE_TEMPLATE
    try:
        # The create route's refusal (``kiro_agent == name or user_agent_named(name)``):
        # the Bot's own file is resolved under its key, and an agent of that name would
        # read as that file (or win over it). The conductor's and the worker's own names
        # are agents' names too.
        names_an_agent = kiro_agent == key or user_agent_named(key) or is_mate_service_agent(key)
    except OSError as exc:
        # An agents folder that cannot be scanned cannot show the name is free.
        raise AppMemberRefused(ROSTER_UNREADABLE) from exc
    if names_an_agent:
        raise AppMemberRefused(NAME_IS_AN_AGENT)
    # After the name: a retry of the create that took the last place is told its name is
    # taken, and only a new name that there is no room.
    if len(_own_rows(cfg, app_name)) >= MAX_OWNED_MEMBERS:
        raise AppMemberRefused(TOO_MANY_MEMBERS)
    member = KiroCrewAgentConfig(
        kiro_agent=kiro_agent,
        workspace=AUTO_WORKSPACE,
        description=description,
        source=app_name,
        display_name=label,
        # The name-seeded icon every create path applies.
        avatar=default_icon_avatar(label or key),
    )
    cfg.agents[key] = member
    previous_store, previous_id = member.memory_store, member.member_id
    previous_workspace = member.workspace
    new_workspace = ""
    prior: dict[str, Any] | None = None
    try:
        require_member_memory_creation(key)
        # The Bot's own file first, then the binding that names it from the start, as
        # the dashboard's create writes them: no Bot is published on a template.
        prior = capture_mate_config(key)
        write_mate_config(key, unbound=True)
        member.kiro_agent = key
        provision_member_memory(cfg, key)
        from kiro_crew.member_goals_default import owe_heartbeat_default_for

        # Before publication: its first goal turns its Heartbeat on (member_goals).
        owe_heartbeat_default_for(cfg, key)
        new_workspace = provision_member_workspace(cfg, key)
        # Publishes the record, its store and its workspace in one locked write.
        persist_member_config(cfg, key, create=True, new_workspace=new_workspace)
    except BaseException as exc:
        if prior is not None:
            # A no-op when the binding landed after all (or another create's did).
            restore_mate_config(key, prior)
        retire_unpublished_workspace(cfg, key, new_workspace, previous_workspace=previous_workspace)
        if member.memory_store != previous_store:
            retire_unpublished_allocation(
                cfg,
                key,
                member.memory_store,
                previous_store=previous_store,
                previous_member_id=previous_id,
            )
        if isinstance(exc, MemberAlreadyExists):
            raise AppMemberRefused(NAME_TAKEN) from exc
        if isinstance(exc, Exception):
            # A Bot file that could not be written (``MateConfigError``), a store or a
            # workspace the host refused: the create is undone and says so.
            logger.warning("app %s: creating a Bot failed", app_name, exc_info=True)
            raise AppMemberRefused(WRITE_FAILED, "the bot could not be created") from exc
        raise
    return _as_member(key, member)


#: The turn the app runs for each of its Bots, one at a time per Bot: the turn's key is
#: the Bot's and the app's, and each turn ends its session when it ends. In this process,
#: one lock per key (an app owns at most :data:`MAX_OWNED_MEMBERS` Bots), bound to the
#: running loop as every module-level lock is (``loop_lock``).
_TURN_LOCKS: dict[str, LoopBoundLock] = {}  # process-cache-ok: per-key locks, no test data


def _turn_lock(key: str) -> LoopBoundLock:
    lock = _TURN_LOCKS.get(key)
    if lock is None:
        lock = _TURN_LOCKS[key] = LoopBoundLock()
    return lock


def _turn_plan(app_name: str, member_id: str) -> tuple[str, str, Any, str, tuple[str, str]]:
    """``(name, turn key, worker execution, work dir, (model, effort))`` of an app's Bot turn.

    The grant and the ownership are read first (:func:`_owned_record`). The Bot's work
    runs on its worker, the record shape its scheduled turn takes
    (``mate_worker.cron_worker_execution``: the worker template on the Bot's own store,
    member and mode kept), with the app named on it, so anything attributed through the
    record is the app's. The worker must run on a harness that carries its per-session
    spec and holds one MCP tool off for one session
    (``ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS``), or the turn's switch-offs could not
    hold. The key is the Bot's private-store thread key with the app appended
    (``members.member_app_turn_session_key``), the one the crew delete's thread teardown
    reaches; a Bot with no private store has no such key and runs nothing. The work dir
    is the Bot's own workspace folder, resolved as its scheduled turn's is
    (``usable_workspace_dir_from_entry``, the base workspace folder for one that is
    sensitive or a broad root). The model and effort are the pair a hand-off to the Bot's
    worker starts on (``worker_start_pair``: a pin that worker's harness refuses is dropped
    before anything opens), an empty half left to the default. Blocking.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS
    from kiro_crew.config.loader_locations import usable_workspace_dir_from_entry
    from kiro_crew.dashboard.handlers.members import _member_thread_slot
    from kiro_crew.dashboard.session_control_parts.session_create_pins import worker_start_pair
    from kiro_crew.execution_context import resolve_member_execution
    from kiro_crew.mate_worker import (
        MATE_WORKER_AGENT,
        crewmate_worker_backend,
        cron_worker_execution,
        worker_kit_backend_refusal,
    )
    from kiro_crew.members import member_app_turn_session_key, member_slug

    cfg, name, record = _owned_record(app_name, member_id)
    if not name:
        raise AppMemberRefused(NOT_OWNED)
    try:
        backend = crewmate_worker_backend(cfg, name)
    except Exception as exc:  # noqa: BLE001 - a harness pin this gateway cannot start
        raise AppMemberRefused(HARNESS_UNSUPPORTED) from exc
    if (
        worker_kit_backend_refusal(backend, cfg, name) is not None
        or backend not in ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS
    ):
        raise AppMemberRefused(HARNESS_UNSUPPORTED)
    try:
        member = resolve_member_execution(cfg, name, app=app_name)
        execution = cron_worker_execution(member, cfg)
        slug = member_slug(name, cfg)
        _slot, store = _member_thread_slot(cfg, name, slug)
        key = member_app_turn_session_key(slug, store, app_name)
        workspace = str(getattr(record, "workspace", "") or "")
        entry = (getattr(cfg, "workspaces", None) or {}).get(workspace)
        # A folder not there yet is created on use, as for the scheduled turn.
        cwd = str(usable_workspace_dir_from_entry(entry, workspace, must_exist=False))
    except Exception as exc:  # noqa: BLE001 - a Bot without its store or file runs nothing
        raise AppMemberRefused(MEMBER_UNAVAILABLE) from exc
    if (
        execution is None
        or execution.member_id != member_id
        or execution.template_id != MATE_WORKER_AGENT
    ):
        raise AppMemberRefused(MEMBER_UNAVAILABLE)
    return name, key, execution, cwd, worker_start_pair(record, cfg, name, backend)


def _bind_turn_session(key: str, execution: Any) -> str:
    """Publish *execution* as the turn session *key*'s, or why it cannot be. Blocking.

    The key's record may already name this Bot's worker for this app from an earlier
    turn (each turn's session is ended, its record kept), and is replaced with the
    current one then; a record that names anything else is not this turn's. Published
    without vouching: the key is never a dashboard slot, so no own-store admission
    reads a vouched entry for it, and its store comes from the roster, never from an app.
    Marks the key as the Bot's worker, so the session takes the worker's backend route.
    """
    from kiro_crew.execution_context import bind_session_execution, read_session_execution
    from kiro_crew.mate_worker import note_worker_session

    try:
        current = read_session_execution(key)
        if current is not None and (
            current.member_id != execution.member_id
            or current.template_id != execution.template_id
            or current.app != execution.app
        ):
            return SESSION_NOT_MEMBER
        bind_session_execution(
            key, execution, replace_existing=current is not None, expected=current, vouch=False
        )
    except Exception:  # noqa: BLE001 - an unreadable or foreign record is not this turn's
        logger.warning("app turn %s: its execution could not be bound", key, exc_info=True)
        return SESSION_NOT_MEMBER
    note_worker_session(key, execution)
    return ""


def _turn_session_refusal(key: str, execution: Any) -> str:
    """Why the held session *key* is not the Bot's worker bound for this turn, or ``""``."""
    from kiro_crew.execution_context import read_session_execution

    try:
        current = read_session_execution(key)
    except Exception:  # noqa: BLE001 - an unreadable record is not this turn's
        return SESSION_NOT_MEMBER
    if current is None or current.with_mode(execution.memory_mode) != execution:
        return SESSION_NOT_MEMBER
    return ""


class AppMembersSDK:
    """``ctx.members`` for one app, whose name the gateway gave its context."""

    __slots__ = ("_app", "_http_app", "_on_denied", "_turns")

    def __init__(
        self,
        app_name: str,
        http_app: Any,
        *,
        on_denied: Callable[[Callable[[], None]], None] = lambda write: write(),
    ) -> None:
        """*http_app* is the gateway's Application, read for its managers on every call.
        *on_denied* is given the write of each ``denied`` row, which the Crew API route
        holds until its answer stands."""
        if not isinstance(app_name, str) or not app_name:
            raise ValueError("an app members SDK needs the app's name")
        self._app = app_name
        self._http_app = http_app
        self._on_denied = on_denied
        # The ``ctx.turns`` turn a Bot's work runs through: its ceiling, gate, approval
        # prompt and admission. Built here, so an app holding this grant alone has it.
        self._turns = AgentTurnSDK.for_http_app(app_name, http_app)

    def _state(self) -> Any:
        getter = getattr(self._http_app, "get", None)
        return getter("state") if callable(getter) else None

    def _refuse(self, operation: str, code: str, resources: str = "") -> AppMemberRefused:
        self._on_denied(
            functools.partial(
                _audit, self._app, operation, "denied", resources=resources, error=code
            )
        )
        return AppMemberRefused(code)

    async def _refresh_defaults(self) -> None:
        """Rebuild the session defaults a Bot appearing or going changes, as the routes do."""
        sessions = getattr(self._state(), "sessions", None)
        if sessions is None:
            return
        try:
            await sessions.refresh_defaults()
        except Exception:  # noqa: BLE001 - the write is durable; staleness only
            logger.warning("app %s: could not refresh session defaults", self._app)

    def _list_blocking(self) -> tuple[AppMember, ...]:
        refused = grant_refusal(self._app)
        if refused:
            raise AppMemberRefused(refused)
        cfg = _load_roster()
        return tuple(_as_member(name, agent) for name, agent in _own_rows(cfg, self._app))

    async def list(self) -> tuple[AppMember, ...]:
        """The app's own Bots, in roster order.

        Raises :class:`AppMemberRefused` (``not_declared``, ``not_approved``,
        ``not_enabled``, ``reserved_name``, ``roster_unreadable``).
        """
        try:
            members = await asyncio.to_thread(self._list_blocking)
        except AppMemberRefused as exc:
            raise self._refuse("app_member_list", exc.code) from None
        _audit(
            self._app, "app_member_list", "allowed", resources=f"members={len(members)}", error=""
        )
        return members

    async def create(self, name: str, *, description: str = "", agent: str = "") -> AppMember:
        """Create a Bot of the app's own, as the dashboard's create makes one.

        *name* is held to the create route's rules (credential shape, the display-name
        rule) and keyed as that route keys it: an id-shaped name is the Bot's key, any
        other is the label of a key derived from it. The Bot gets its own file, a private
        memory store and a workspace of its own, runs the conductor and its worker as
        every Bot does, and names the app as its source. A name another Bot has or shows
        is never taken over (``name_taken``), and nor is an agent's
        (``name_is_an_agent``).

        *agent* (level 63), when given, is one of the app's own agents, by the name its
        spec declares (``not_own_agent`` otherwise, and no Bot is made). The new Bot is
        given that agent's abilities as the Bot editor's Add abilities gives them: its
        servers, skills, resources and directions on the Bot's own file, its limits
        joined to the file's, and its hooks, permissions and tool settings on the Bot's
        worker, never the Bot's chat. An add the worker cannot carry exactly, on a harness
        that applies none of them, or that would grant anything (an approval, or a tool
        setting that lets a tool run without a prompt) is ``agent_uncarried``, and the
        Bot made for it is deleted again. The make, the add or its undo, and the audit
        row are one step a cancellation waits for, so a create cut off is either a
        whole Bot on its agent or no Bot. Raises :class:`AppMemberRefused`.
        """
        from kiro_crew.dashboard.chat_utils_awaits import run_to_completion
        from kiro_crew.members import SelfUpdateError, clean_description

        operation = "app_member_create"
        try:
            # The one rule for a Bot's description, which every roster surface and the
            # Bot's own prompt render: controls dropped, a length cap, no credential.
            description = clean_description(description)
        except SelfUpdateError:
            raise self._refuse(operation, INVALID_DESCRIPTION) from None
        refused = await asyncio.to_thread(grant_refusal, self._app)
        if refused:
            raise self._refuse(operation, refused)
        if agent != "":
            from kiro_crew.apps.app_members_agent import is_own_agent

            # Asked before anything is made: the common refusal leaves no Bot to undo.
            if not await asyncio.to_thread(is_own_agent, self._app, agent):
                raise self._refuse(operation, NOT_OWN_AGENT)
        return await run_to_completion(self._make(name, description, agent, operation))

    async def _make(self, name: str, description: str, agent: str, operation: str) -> AppMember:
        """:meth:`create` past its up-front checks: the make, the add and the audit row."""
        from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread
        from kiro_crew.dashboard.handlers.agents import _get_config_lock

        try:
            # The dashboard create's lock, so the count, the keying and the publish see
            # one roster; the grant is read again inside it.
            async with _get_config_lock():
                # Drained: a cancellation waits for the write to end, so the lock is never
                # released while a create still counts, keys or publishes under it.
                member = await drained_to_thread(_create_blocking, self._app, name, description)
        except AppMemberRefused as exc:
            if exc.code == WRITE_FAILED:
                _audit(self._app, operation, "failed", resources="", error=WRITE_FAILED)
                raise
            raise self._refuse(operation, exc.code) from None
        resources = f"member={member.member_id} name={member.name!r}"
        if agent:
            await self._give_agent(member, agent, operation)
            resources = f"{resources} agent={agent!r}"
        await self._refresh_defaults()
        _audit(self._app, operation, "allowed", resources=resources, error="")
        return member

    async def _give_agent(self, member: AppMember, agent: str, operation: str) -> None:
        """Give the new Bot *member* the abilities of the app's own *agent*, or delete it.

        The add runs as the Bot editor's does: under the MCP overlay refresh and the
        dashboard's config lock (``save_and_refresh_overlays``), so a gateway-routed
        server it copies reaches the Bot's overlay, then announced as a write into the
        agents folder. A server the running broker cannot take in place is not
        applied, never a broker restart: no owner saw this add before it ran. A refused or failed add deletes the Bot through
        :meth:`_undo_create`, so no Bot is left without the agent it was made for.
        """
        from kiro_crew.apps.app_members_agent import (
            MEMBER_CHANGED,
            AgentAbilitiesRefused,
            add_agent_abilities,
        )
        from kiro_crew.dashboard.handlers.agent_capabilities import save_and_refresh_overlays

        try:
            # No owner saw a preview of this add, so it never restarts the broker.
            await save_and_refresh_overlays(
                lambda: add_agent_abilities(self._app, member.name, member.member_id, agent),
                may_restart_broker=False,
            )
        except AgentAbilitiesRefused as exc:
            await self._undo_create(member)
            code = {"not_own_agent": NOT_OWN_AGENT, MEMBER_CHANGED: WRITE_FAILED}.get(
                exc.code, AGENT_UNCARRIED
            )
            detail = f"{exc.code}: {exc.detail}" if exc.detail else exc.code
            resources = f"member={member.member_id} agent={agent!r} reason={detail}"
            self._refuse(operation, code, resources)
            raise AppMemberRefused(code, detail) from None
        except BaseException as exc:
            await self._undo_create(member)
            if not isinstance(exc, Exception):
                raise
            logger.warning("app %s: giving a Bot its agent failed", self._app, exc_info=True)
            _audit(self._app, operation, "failed", resources="", error=WRITE_FAILED)
            raise AppMemberRefused(WRITE_FAILED, "the bot could not be created") from None
        await self._announce_agents_written()

    async def _undo_create(self, member: AppMember) -> None:
        """Delete the Bot :meth:`create` just made, as :meth:`retire` deletes one. Never raises.

        Armed as a retire is, so only the Bot this create made is deleted. The grant is
        not asked again: the undo is the create's own, and a grant revoked meanwhile must
        not keep its half-made Bot. A delete that did not happen is logged with the
        member id: the Bot is still the app's own to retire. A Bot already gone is not.
        """
        from kiro_crew.dashboard.handlers.agents import _delete_crew_member

        try:
            cfg = await asyncio.to_thread(_load_roster)
            rows = [
                (name, record)
                for name, record in _own_rows(cfg, self._app)
                if record.member_id == member.member_id
            ]
            if not rows:
                return
            if len(rows) != 1:
                logger.warning(
                    "app %s: Bot %s was not deleted: ambiguous", self._app, member.member_id
                )
                return
            name, record = rows[0]
            outcome = await _delete_crew_member(
                self._state(),
                name,
                expected_member_id=member.member_id,
                armed=True,
                expected_source=self._app,
                expected_store=record.memory_store,
                caller=f"app:{self._app}",
                source="app_context",
            )
        except Exception:  # noqa: BLE001 - the refusal stands; the Bot stays retirable
            logger.warning("app %s: Bot %s was not deleted: failed", self._app, member.member_id)
            return
        if outcome not in ("deleted", "not_found"):
            logger.warning(
                "app %s: Bot %s was not deleted: %s", self._app, member.member_id, outcome
            )
        # Defaults that named the Bot for a moment are rebuilt, as after a retire.
        await self._refresh_defaults()

    async def _announce_agents_written(self) -> None:
        """Tell the dashboard a Bot's file changed, as the Add abilities route does."""
        state = self._state()
        if state is None:
            return
        from kiro_crew.dashboard import agent_folders

        try:
            await agent_folders.announce_written(state)
        except Exception:  # noqa: BLE001 - the write is durable; staleness only
            logger.debug("app %s: agents folder announce failed", self._app, exc_info=True)

    @masks_errors
    async def run(
        self,
        member_id: str,
        text: str,
        *,
        timeout_secs: float | None = None,
        cancel_ack_secs: float = DEFAULT_CANCEL_ACK_SECS,
    ) -> MemberTurnReply:
        """Run one turn of the app's own Bot *member_id* on *text*; the Bot's reply, a
        :class:`MemberTurnReply` that also carries the turn's ``response_id`` and ``usage``.

        The turn is the Bot's work, so it runs on the Bot's worker, as its scheduled turn
        does: its own servers, tools, limits and memory store. It runs on a session of the
        app's own for that Bot, never the thread the person shares with it, so it inherits
        none of that thread's approvals; the session starts fresh for each turn and ends
        when the turn ends, and retiring the Bot ends a turn in flight. Turns for one Bot
        run one at a time. The worker's spec for this session holds no tool that starts
        or schedules other work: no session control, no sub-agent, task, workflow, monitor
        or webhook tool, and no scheduling server, on a harness that can hold them off.
        Every call goes through the ``ctx.turns`` gate under the app, judged under the
        Bot's name and the agent the session runs, the stricter verdict holding; a call
        the gate does not settle asks the owner; the turn is admitted as Crew automation.
        The text is the whole prompt. Raises :class:`AppMemberRefused` for this seam's
        refusals (``harness_unsupported`` for a harness that cannot hold them off), and
        whatever a ``ctx.turns`` turn raises for its own: ``AgentTurnRefused`` for the
        spawn ceiling, ``asyncio.TimeoutError`` past *timeout_secs*, ``TurnRefused`` for
        admission.
        """
        from kiro_crew.dashboard import remote_credential_stops

        operation = "app_member_turn"
        # Taken as the run is asked for, before it waits behind the Bot's other turns.
        remote_mark = remote_credential_stops.count()
        try:
            member_id = _check_member_id(member_id)
            if not isinstance(text, str):
                raise AppMemberRefused(INVALID_TEXT)
            name, key, execution, cwd, (model, effort) = await asyncio.to_thread(
                _turn_plan, self._app, member_id
            )
        except AppMemberRefused as exc:
            raise self._refuse(operation, exc.code, f"member={member_id!r}") from None
        response_id = "resp_" + uuid.uuid4().hex
        resources = f"member={member_id} session={key} response={response_id}"

        from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread

        async def bind() -> None:
            # Drained, under the turn lock, as the create's write is under the config lock.
            refused = await drained_to_thread(_bind_turn_session, key, execution)
            if refused:
                raise self._refuse(operation, refused, resources)

        async def verify(_sessions: Any) -> None:
            # The session held must be the Bot's worker bound for this turn, and the Bot
            # still the app's own: a retire or a revoked grant that landed while the
            # session opened stops the turn before it streams.
            refused = await asyncio.to_thread(_turn_session_refusal, key, execution)
            if refused:
                raise self._refuse(operation, refused, resources)
            try:
                _cfg, still, _record = await asyncio.to_thread(_owned_record, self._app, member_id)
            except AppMemberRefused as exc:
                raise self._refuse(operation, exc.code, resources) from None
            if still != name:
                raise self._refuse(operation, NOT_OWNED, resources)
            _audit(self._app, operation, "allowed", resources=resources, error="")

        async with _turn_lock(key):
            try:
                reply, usage = await self._turns.run_member_turn(
                    key,
                    text,
                    bot=name,
                    agent=execution.template_id,
                    cwd=cwd,
                    model=model,
                    reasoning_effort=effort,
                    before_open=bind,
                    verify_open=verify,
                    timeout_secs=timeout_secs,
                    cancel_ack_secs=cancel_ack_secs,
                    remote_mark=remote_mark,
                )
            finally:
                from kiro_crew.members import forget_crewmate_worker_session

                forget_crewmate_worker_session(key)
        return MemberTurnReply(reply, response_id=response_id, usage=_usage_of(usage))

    async def retire(self, member_id: str) -> bool:
        """Delete the app's own Bot *member_id*; ``True`` once deleted.

        ``False`` when no Bot carries the id any more (the owner deleted it). The delete
        is the dashboard's own: its avatar, goal check-ins, thread sessions (the app's
        turn session among them, a turn in flight included), worktrees and private
        template copy go with it, and its memory store is kept as every delete keeps
        one. Raises
        :class:`AppMemberRefused`: ``not_owned`` for any Bot but the app's own,
        ``member_changed`` when it was renamed or re-made meanwhile and
        ``member_is_default`` while it is the default agent.
        """
        operation = "app_member_retire"
        try:
            member_id = _check_member_id(member_id)
            _cfg, name, record = await asyncio.to_thread(_owned_record, self._app, member_id)
        except AppMemberRefused as exc:
            raise self._refuse(operation, exc.code, f"member={member_id!r}") from None
        resources = f"member={member_id}"
        if not name:
            _audit(self._app, operation, "allowed", resources=f"{resources} gone", error="")
            return False
        from kiro_crew.dashboard.handlers.agents import _delete_crew_member

        try:
            # Armed with everything that made the Bot the app's, re-read under the
            # delete's own lock: a Bot a person made meanwhile on its kept store carries
            # the same id, and is still not erased.
            outcome = await _delete_crew_member(
                self._state(),
                name,
                expected_member_id=member_id,
                armed=True,
                expected_source=self._app,
                expected_store=record.memory_store,
                caller=f"app:{self._app}",
                source="app_context",
            )
        except Exception:  # noqa: BLE001 - a delete that raised answers, it does not leak
            logger.warning("app %s: retiring Bot %s failed", self._app, member_id, exc_info=True)
            _audit(self._app, operation, "failed", resources=resources, error=WRITE_FAILED)
            raise AppMemberRefused(WRITE_FAILED) from None
        if outcome == "default_agent":
            raise self._refuse(operation, MEMBER_IS_DEFAULT, resources)
        if outcome != "deleted":
            raise self._refuse(operation, MEMBER_CHANGED, resources)
        # A job or a chat that still names the Bot resolves its old binding until the
        # defaults are rebuilt, as after the dashboard's delete.
        await self._refresh_defaults()
        _audit(self._app, operation, "allowed", resources=f"{resources} name={name!r}", error="")
        return True


__all__ = [
    "AGENT_UNCARRIED",
    "HARNESS_UNSUPPORTED",
    "INVALID_DESCRIPTION",
    "INVALID_MEMBER",
    "INVALID_NAME",
    "INVALID_TEXT",
    "MAX_OWNED_MEMBERS",
    "MEMBER_CHANGED",
    "MEMBER_IS_DEFAULT",
    "MEMBER_UNAVAILABLE",
    "NAME_IS_AN_AGENT",
    "NAME_TAKEN",
    "NOT_APPROVED",
    "NOT_DECLARED",
    "NOT_ENABLED",
    "NOT_OWNED",
    "NOT_OWN_AGENT",
    "PERMISSION",
    "RESERVED_NAME",
    "ROSTER_UNREADABLE",
    "SESSION_NOT_MEMBER",
    "TOO_MANY_MEMBERS",
    "WRITE_FAILED",
    "AppMember",
    "AppMemberRefused",
    "AppMembersSDK",
    "MemberTurnReply",
    "grant_refusal",
]
