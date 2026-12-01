"""``ctx.members``: the Bots an app creates and retires, only its own.

The owner's ruling D6 (option A, "write only its own share") lets an app create and
retire Bots of its own, declared in its manifest and shown at install. This seam (App Kit
level 33) is that shape, on the owners the dashboard's Bots already run through:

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
  any Bot on its own file.
* :meth:`AppMembersSDK.retire` deletes one through the dashboard delete's own steps
  (``_delete_crew_member``), armed with the Bot's ``member_id``, source and store re-read
  under its lock, with every teardown step that delete runs.
* A Bot's turns are not this seam's: an app gives its Bots no work through it. A turn
  on a Bot's thread can start other sessions (its session control and sub-agent tools,
  some pre-approved by the Bot's own spec) that would run outside the app's governance,
  so running a Bot's turn for an app waits on a design of its own.

Every refusal raises :class:`AppMemberRefused` with a code and writes one Security Event
Log ``denied`` row under ``app:<name>``; a call that completes writes an ``allowed`` row,
and a create or retire that broke part way a ``failed`` row. No method takes an app name.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

#: The manifest key under ``permissions`` that declares this capability.
PERMISSION = "members"

#: The live manifest does not declare ``permissions.members``.
NOT_DECLARED = "not_declared"
#: An update or a re-registration added the grant, and the owner has not approved it.
NOT_APPROVED = "not_approved"
#: The owner's enable marker is absent, or the grant cannot be read.
NOT_ENABLED = "not_enabled"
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
#: A member id that is not a non-empty string of at most 256 characters.
INVALID_MEMBER = "invalid_member"
#: The Bot is not the app's own: a person's, another app's, or not one Bot.
NOT_OWNED = "not_owned"
#: The Bot changed while it was being retired: renamed, or re-made under its name.
MEMBER_CHANGED = "member_changed"
#: The Bot is the default agent, which the owner must change first.
MEMBER_IS_DEFAULT = "member_is_default"
#: Provisioning, publishing or deleting the Bot failed part way (a ``failed`` row).
WRITE_FAILED = "write_failed"

#: Most Bots one app may own at a time. A proposal, to be confirmed.
MAX_OWNED_MEMBERS = 64

#: Longest member id accepted; a real one is far shorter.
_MEMBER_ID_MAX_CHARS = 256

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

    The live manifest first, then the owner's approval of it (``members_grant``: an
    install approves what its trust prompt listed, an update that adds the grant waits
    for the owner), then the owner's sealed enable marker. An app named like a core
    source never holds the grant: every Bot a person makes names that source.
    """
    try:
        if app_name in _core_sources():
            return RESERVED_NAME
        from kiro_crew.apps import host_exec_grants
        from kiro_crew.apps.manager import get_app_manifest
        from kiro_crew.apps.members_grant import members_approved

        manifest = get_app_manifest(app_name)
        if manifest is None or getattr(manifest.permissions, PERMISSION, False) is not True:
            return NOT_DECLARED
        if not members_approved(app_name):
            return NOT_APPROVED
        return "" if host_exec_grants.host_exec_granted(app_name) else NOT_ENABLED
    except Exception:  # noqa: BLE001 - an unreadable grant is no grant
        logger.warning("app %s: the members grant could not be read", app_name)
        return NOT_ENABLED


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


def _as_member(name: str, agent: Any) -> AppMember:
    return AppMember(
        member_id=agent.member_id,
        name=name,
        display_name=getattr(agent, "display_name", "") or "",
        description=getattr(agent, "description", "") or "",
    )


def _check_member_id(member_id: object) -> str:
    if (
        isinstance(member_id, str)
        and 0 < len(member_id) <= _MEMBER_ID_MAX_CHARS
        and member_id.strip() == member_id
    ):
        return member_id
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
    if len(_own_rows(cfg, app_name)) >= MAX_OWNED_MEMBERS:
        raise AppMemberRefused(TOO_MANY_MEMBERS)
    keyed = key_new_crew(name, "", cfg.agents)
    if keyed.taken:
        raise AppMemberRefused(NAME_TAKEN)
    key, label = keyed.key, keyed.display_name
    try:
        # The create route's refusal: the Bot's own file is resolved under its key, and
        # an agent of that name would read as that file (or win over it). The
        # conductor's and the worker's own names are agents' names too.
        names_an_agent = (
            key == DEFAULT_CREWMATE_TEMPLATE or is_mate_service_agent(key) or user_agent_named(key)
        )
    except OSError as exc:
        # An agents folder that cannot be scanned cannot show the name is free.
        raise AppMemberRefused(ROSTER_UNREADABLE) from exc
    if names_an_agent:
        raise AppMemberRefused(NAME_IS_AN_AGENT)
    member = KiroCrewAgentConfig(
        kiro_agent=DEFAULT_CREWMATE_TEMPLATE,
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
            raise AppMemberRefused(WRITE_FAILED, "the Bot could not be created") from exc
        raise
    return _as_member(key, member)


class AppMembersSDK:
    """``ctx.members`` for one app, whose name the gateway gave its context."""

    __slots__ = ("_app", "_http_app")

    def __init__(self, app_name: str, http_app: Any) -> None:
        """*http_app* is the gateway's Application, whose state the delete reads."""
        if not isinstance(app_name, str) or not app_name:
            raise ValueError("an app members SDK needs the app's name")
        self._app = app_name
        self._http_app = http_app

    def _state(self) -> Any:
        getter = getattr(self._http_app, "get", None)
        return getter("state") if callable(getter) else None

    def _refuse(self, operation: str, code: str, resources: str = "") -> AppMemberRefused:
        _audit(self._app, operation, "denied", resources=resources, error=code)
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

    async def create(self, name: str, *, description: str = "") -> AppMember:
        """Create a Bot of the app's own, as the dashboard's create makes one.

        *name* is held to the create route's rules (credential shape, the display-name
        rule) and keyed as that route keys it: an id-shaped name is the Bot's key, any
        other is the label of a key derived from it. The Bot gets its own file, a private
        memory store and a workspace of its own, runs the conductor and its worker as
        every Bot does, and names the app as its source. A name another Bot has or shows
        is never taken over (``name_taken``), and nor is an agent's
        (``name_is_an_agent``). Raises :class:`AppMemberRefused`.
        """
        from kiro_crew.dashboard.handlers.agents import _get_config_lock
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
        try:
            # The dashboard create's lock, so the count, the keying and the publish see
            # one roster; the grant is read again inside it.
            async with _get_config_lock():
                member = await asyncio.to_thread(_create_blocking, self._app, name, description)
        except AppMemberRefused as exc:
            if exc.code == WRITE_FAILED:
                _audit(self._app, operation, "failed", resources="", error=WRITE_FAILED)
                raise
            raise self._refuse(operation, exc.code) from None
        await self._refresh_defaults()
        _audit(
            self._app,
            operation,
            "allowed",
            resources=f"member={member.member_id} name={member.name!r}",
            error="",
        )
        return member

    async def retire(self, member_id: str) -> bool:
        """Delete the app's own Bot *member_id*; ``True`` once deleted.

        ``False`` when no Bot carries the id any more (the owner deleted it). The delete
        is the dashboard's own: its avatar, goal check-ins, thread sessions, worktrees and
        private template copy go with it, and its memory store is kept as every delete keeps one. Raises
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
    "INVALID_DESCRIPTION",
    "INVALID_MEMBER",
    "INVALID_NAME",
    "MAX_OWNED_MEMBERS",
    "MEMBER_CHANGED",
    "MEMBER_IS_DEFAULT",
    "NAME_IS_AN_AGENT",
    "NAME_TAKEN",
    "NOT_APPROVED",
    "NOT_DECLARED",
    "NOT_ENABLED",
    "NOT_OWNED",
    "PERMISSION",
    "RESERVED_NAME",
    "ROSTER_UNREADABLE",
    "TOO_MANY_MEMBERS",
    "WRITE_FAILED",
    "AppMember",
    "AppMemberRefused",
    "AppMembersSDK",
    "grant_refusal",
]
