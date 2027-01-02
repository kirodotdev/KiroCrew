"""Session selection is part of the canonical execution record.

It also holds the Crew Bot binding a channel starts a session with
(:class:`ChannelCrew`, :func:`resolve_channel_crew`, :func:`chat_runs_bot`), so a
Slack thread and a Discord or Telegram conversation that resumed a dashboard chat
collapse a Bot to its template by one rule.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import uuid
from dataclasses import dataclass
from dataclasses import replace as dataclass_replace
from typing import Any, NamedTuple

from kiro_crew.agent_spec_format import NATIVE_SKILL_ALIAS_PREFIX
from kiro_crew.config.loader import (
    ResolvedBindings,
    refresh_materialized_agents,
    resolve_agent_bindings,
)
from kiro_crew.execution_context import (
    ExecutionContext,
    MemoryStoreRef,
    adopt_removed_synced_crewmate,
    bind_session_execution,
    member_config_for_id,
    read_session_execution,
    read_session_execution_from,
    resolve_member_execution,
)
from kiro_crew.memory_stores import UnknownMemoryStore

logger = logging.getLogger(__name__)

_LEGACY_BINDING_FIELDS = ("memory_store", "memory_mode")


class SelectionChange(NamedTuple):
    """What one selection write replaced, so a rollback can put it back.

    ``prior`` is the execution record the session carried before the write and
    ``published`` the one the write committed. A session with no execution
    record can still carry a binding of its own in the metadata line's
    ``memory_store`` / ``memory_mode`` fields (a transcript written before the
    execution record existed). The write overwrites both, so ``legacy`` keeps
    their raw pre-write values; a field the line did not carry is absent from it.
    """

    prior: dict[str, Any] | None
    published: dict[str, Any]
    legacy: dict[str, Any] | None = None


def _legacy_binding(session_key: str) -> dict[str, Any] | None:
    """The metadata line's own binding fields, read before a write replaces them."""
    if not session_key or session_key.startswith("subagent:"):
        return None
    from kiro_crew.history import ConversationLog

    metadata, readable = ConversationLog().get_metadata_status(session_key)
    if not readable:
        return None
    return {field: metadata[field] for field in _LEGACY_BINDING_FIELDS if field in metadata}


def _revision(execution: ExecutionContext | None) -> str:
    return (
        hashlib.sha256(json.dumps(execution.to_record(), sort_keys=True).encode()).hexdigest()
        if execution
        else ""
    )


def session_agent_selection_name(
    session_key: str, *, line: dict[str, Any] | None = None
) -> str | None:
    """The agent the session's execution record names. *line* is its metadata line, for a
    caller that has just read it."""
    execution = (
        read_session_execution(session_key)
        if line is None
        else read_session_execution_from(session_key, line)
    )
    return (execution.selection_name or execution.template_id) if execution else None


def session_agent_selection_kind(session_key: str, agent_name: str) -> str:
    execution = read_session_execution(session_key)
    return (
        execution.selection_kind
        if execution and agent_name == (execution.selection_name or execution.template_id)
        else ""
    )


def _source_of_view(name: str) -> str:
    """The agent a stored skill-view name was built from, or *name* unchanged.

    A conversation recorded while the native skill projection was on can hold a
    generated ``kirocrew-skill-view-<digest>`` name as its agent. That name is a
    file the projection wrote, and a boot drain or an operator may have removed
    it since, so resolving it by name finds nothing and the turn is refused.
    The projection records which agent each view was built from (its ownership
    sidecar, or the view ledger), and :func:`source_agent_name` reads that record
    even after the view file is gone. A view nothing records stays as it is, so
    it resolves to nothing and is refused rather than guessed.

    Blocking: it may read one sidecar. Every caller of
    :func:`resolve_session_agent_bindings` runs it off the event loop.
    """
    if not name.startswith(NATIVE_SKILL_ALIAS_PREFIX):
        return name
    # Deferred: the driver module pulls in the ACP stack, which a plain agent
    # name never needs.
    from kiro_crew.agent_sdk.drivers import acp as acp_driver

    source = acp_driver.skill_view_source_agent(name)
    return name if source is None else source


def _member_record_agent(bound_kiro_agent: str, template_id: str) -> str:
    """The agent a ``member`` record's chat runs.

    The conductor when the member's CURRENT bound ``kiro_agent`` from config owns a
    crewmate file (``mate_worker.member_record_template``), whatever older template
    the record kept (a pre-conductor ``kirocrew-conductor``). Any other member runs
    its recorded *template_id* through ``mate_worker.member_chat_agent``, so a
    record naming the crewmate's own file still chats on the conductor and a
    shared-agent crewmate keeps the agent its thread recorded. No record is
    rewritten.
    """
    from kiro_crew.mate_worker import (
        MATE_CONDUCTOR_AGENT,
        member_chat_agent,
        member_record_template,
    )

    if member_record_template(template_id, bound_kiro_agent) == MATE_CONDUCTOR_AGENT:
        return MATE_CONDUCTOR_AGENT
    return member_chat_agent(template_id)


def _member_record_agents(member_cfg: Any, template_id: str) -> tuple[str, str]:
    """``(record, new_chat)`` for a ``member`` record whose member row is *member_cfg*.

    *record* is :func:`_member_record_agent` under the member's current binding;
    *new_chat* is ``member_template_id`` of the row, what a new chat with the
    member records (``resolve_member_execution``), and ``""`` when the config no
    longer names the member (*member_cfg* None). One ownership read of the
    binding answers both: a binding whose new chat is not the conductor owns no
    crewmate file, so the record is read without asking again, and a binding the
    agents snapshot does not know is rescanned once, not twice.
    """
    from kiro_crew.config.loader import member_template_id
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT

    if member_cfg is None:
        return _member_record_agent("", template_id), ""
    new_chat = member_template_id(member_cfg)
    bound = ""
    if new_chat == MATE_CONDUCTOR_AGENT:
        bound = getattr(member_cfg, "kiro_agent", "") or ""
    return _member_record_agent(bound, template_id), new_chat


def _record_member_row(config: Any, execution: ExecutionContext) -> tuple[str, Any]:
    """``(selection, member row)`` of a record; the row only for a member with an id."""
    # Member display labels may change; the durable ID and store do not.
    if execution.member_id is not None and execution.selection_kind == "member":
        try:
            return member_config_for_id(config, execution.member_id)
        except UnknownMemoryStore:
            return execution.selection_name or execution.member_id, None
    return execution.selection_name or execution.template_id, None


def _record_agents(execution: ExecutionContext, member_cfg: Any) -> tuple[str, str | None]:
    """``(agent the chat runs, new-chat agent or None)``; a template id stays exact."""
    kiro_agent = _source_of_view(execution.template_id)
    if execution.selection_kind == "member":
        return _member_record_agents(member_cfg, kiro_agent)
    return kiro_agent, None


def chat_record_agent(config: Any, execution: ExecutionContext) -> str:
    """The ``kiro_agent`` :func:`resolve_session_agent_bindings` reads off *execution*."""
    member_cfg = _record_member_row(config, execution)[1]
    return _record_agents(adopt_removed_synced_crewmate(execution, config), member_cfg)[0]


def resolve_session_agent_bindings(
    resolver,
    config,
    session_key: str,
    agent_name: str | None,
    *project_dir,
    agent_kind: str = "",
) -> ResolvedBindings:
    """Bindings for a session: its execution record when one exists, else the
    slot's own name resolved in the namespace the slot was STAMPED in.

    *agent_kind* is the slot's ``agent_kind`` (``"member"`` / ``"template"`` /
    ``""``). It decides only the record-less resolve: a record carries its own
    kind and stays authoritative. Without it a template-stamped slot whose name a
    crewmate also uses resolves member-first and binds that crewmate's store and
    pin to a chat that never picked it; the owner's create writes the record at
    once, but a non-owner create (an app token) leaves the first send to resolve
    from the stamp alone.
    """
    execution = read_session_execution(
        session_key, repair_project=project_dir[0] if project_dir else None
    )
    # A crewmate's worker runs on its crewmate's backend: publishing the key here,
    # on the read every turn and resume prefetch makes before allocating, is what
    # the backend selection then reads (``members.select_provider_backend``).
    from kiro_crew.mate_worker import note_worker_session

    note_worker_session(session_key, execution)
    # No name and no record is the default TEMPLATE, not the default crewmate
    # alias: the resolver answers an empty name with that session.
    selected = agent_name or ""
    # The member's CURRENT row from config, when its record names one.
    member_cfg: Any = None
    if execution is not None:
        selected, member_cfg = _record_member_row(config, execution)
    selected = _source_of_view(selected)
    if execution is not None:
        # The decoder already re-reads a record bound to a pruned synced
        # crewmate as its template; answering against the CALLER's config
        # snapshot keeps this resolve consistent with the config it is given.
        execution = adopt_removed_synced_crewmate(execution, config)
    if execution is not None:
        kind_kwargs = {"selection_kind": execution.selection_kind, "execution_context": execution}
    elif agent_kind in ("member", "template"):
        kind_kwargs = {"selection_kind": agent_kind}
    else:
        kind_kwargs = {}
    try:
        bindings = resolver(
            config,
            selected,
            *project_dir,
            validate_memory_files=False,
            **kind_kwargs,
        )
    except StopIteration as exc:
        raise UnknownMemoryStore("Conversation agent selection is unavailable") from exc
    if execution is not None:
        bindings.memory_store_name = execution.store.store_id
        bindings.kiro_agent, new_chat = _record_agents(execution, member_cfg)
        if new_chat is not None:
            bindings.new_chat_agent = new_chat
        bindings.execution_context = execution
    bindings.selection_revision = _revision(execution)
    return bindings


def record_provider_agent_switch(config, session_key, prior_agent, new_agent, project_dir):
    prior = read_session_execution(session_key)
    selected = resolve_agent_bindings(config, new_agent, project_dir, selection_kind="template")
    if not selected.requested_resolved:
        # kiro-cli switched to a spec on disk that the snapshot may not hold yet.
        refresh_materialized_agents()
        selected = resolve_agent_bindings(config, new_agent, project_dir, selection_kind="template")
    if not selected.requested_resolved:
        raise UnknownMemoryStore("Conversation agent selection is unavailable")
    selected.selection_revision = _revision(prior)
    if prior is not None:
        # A provider template event changes behavior, never the memory owner.
        # A session with no member id (an ordinary chat on the default template,
        # or a legacy one recorded as the default alias with kind "member")
        # selects the TEMPLATE, so its kind must say so too.
        # Left as "member", the next turn resolves the template name in the
        # member namespace, where an agent that is only a spec file (not a
        # config.agents key) is unresolvable, and the turn is refused.
        unowned = prior.member_id is None
        selected.execution_context = dataclass_replace(
            prior,
            template_id=selected.kiro_agent,
            selection_name=new_agent if unowned else prior.selection_name,
            selection_kind="template" if unowned else prior.selection_kind,
        )
    # Carrying the owner over means carrying it out of the session's OWN record,
    # which the session can rewrite, so this publication must not vouch for it.
    # Without `vouch`, a caller that forges its record to name a peer's store and
    # then triggers a template switch gets that store vouched here, and the
    # own-store admission's two independent sources become one it controls. With no
    # prior there is nothing carried and the store is the resolved one, so it stands.
    return record_agent_selection(session_key, new_agent, selected, vouch=prior is None)


def _template_selection(bindings, kind: str) -> str:
    """What a template session with no name of its own selected: its template.

    A plain session is the default template; it reports no alias, so the
    template it runs IS the selection, and recording it keeps the conversation
    on that template even if a crewmate of the same name is discovered later.
    """
    return bindings.kiro_agent if kind == "template" else ""


def record_agent_selection(
    session_key,
    agent_name,
    bindings,
    *,
    replace=False,
    memory_mode=None,
    vouch=False,
    created_at="",
):
    kind = getattr(bindings, "selection_kind", "")
    selected = agent_name or bindings.resolved_alias or _template_selection(bindings, kind)
    if kind not in ("member", "template") or not selected or not bindings.requested_resolved:
        return None
    prior = read_session_execution(session_key)
    if not replace and _revision(prior) != (getattr(bindings, "selection_revision", "") or ""):
        raise UnknownMemoryStore("Conversation selection changed during preparation")
    execution = getattr(bindings, "execution_context", None)
    if not isinstance(execution, ExecutionContext):
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.execution_context import stricter_memory_mode

        mode = stricter_memory_mode(
            prior.memory_mode if prior else "persistent", memory_mode or "persistent"
        )
        app = prior.app if prior else ""
        if kind == "member":
            execution = resolve_member_execution(
                KiroCrewConfig.load(),
                selected,
                memory_mode=mode,
                app=app,
                validate_memory_files=False,
            )
        else:
            if prior and prior.member_id:
                # Same carried owner as the provider-switch path above, same reason
                # not to vouch for it.
                execution = dataclass_replace(prior, template_id=bindings.kiro_agent)
                vouch = False
            else:
                execution = ExecutionContext(
                    None,
                    MemoryStoreRef(bindings.memory_store_name or "default"),
                    "template",
                    bindings.kiro_agent,
                    mode,
                    app,
                    selected,
                )
    if memory_mode is not None:
        execution = execution.with_mode(memory_mode)
    if prior == execution and not replace:
        # Nothing to publish, and deliberately nothing vouched either. A session's
        # own-store authority is held only in this process, so a restart drops it
        # while the durable record survives -- and re-establishing it HERE cannot be
        # done safely, because every value reachable on this path resolves through
        # something the session itself can influence. The record is written by the
        # session. The slot's store is rehydrated from that record. `execution` is
        # built from it on the provider-switch path. And config is looked up by the
        # record's own ``member_id`` a few lines above, so a config re-read agrees
        # with a forged record by construction instead of checking it.
        #
        # A restart therefore drops the own-store admission until a gate-verified
        # admission re-vouches it, or the owner starts a new chat with the agent.
        # Picking the agent again does not: it ends here, or on the `replace` path
        # below, which publishes with this call's `vouch` (False from the owner's
        # switch). That is the fail-closed direction, and a regression test pins
        # the refusal so it is a stated property rather than something
        # rediscovered later.
        return None
    execution = dataclass_replace(execution, selection_revision=uuid.uuid4().hex)
    # With no execution record, the line's own store and mode are the binding the
    # publication below overwrites, so they are captured first for the rollback.
    legacy = _legacy_binding(session_key) if prior is None else None
    # The comparison above is backed by the session record CAS during publication.
    bind_session_execution(
        session_key,
        execution,
        replace_existing=True,
        expected=prior,
        vouch=vouch,
        created_at=created_at,
    )
    bindings.execution_context = execution
    return SelectionChange(prior.to_record() if prior else None, execution.to_record(), legacy)


def restore_agent_selection(session_key: str, change: SelectionChange | None) -> None:
    if change is None:
        return
    from kiro_crew.history import ConversationLog
    from kiro_crew.history_rewrite import rewrite_transcript

    prior, published, legacy = change
    from kiro_crew.execution_context import restore_live_session_execution

    if restore_live_session_execution(session_key, prior, published):
        return
    log = ConversationLog()
    with log._locked(session_key):
        metadata, readable = log._read_metadata_status(session_key)
        if not readable or metadata.get("execution_context") != published:
            return
        if prior is not None:
            # Synced: the rollback restores the session's memory contract.
            log._metadata_projection._update_metadata_locked(
                session_key,
                {
                    "execution_context": prior,
                    "memory_store": (
                        ""
                        if prior["store"]["store_id"] == "default"
                        else prior["store"]["store_id"]
                    ),
                    "memory_mode": prior["memory_mode"],
                },
                durable=True,
            )
            return
        path = log._path(session_key)
        from kiro_crew.history_projection import _head_and_undecodable_rows
        from kiro_crew.history_schema import without_running_turn
        from kiro_crew.history_state_line import folded

        # Rows that are not UTF-8 are carried through as bytes, as every
        # metadata-line write carries them.
        data = folded(path.read_bytes())
        split = _head_and_undecodable_rows(data)
        body = b""
        if split is not None:
            rows, body = [split[0]], split[1]
        else:
            with io.TextIOWrapper(io.BytesIO(data), encoding="utf-8") as text:
                rows = text.read().splitlines(keepends=True)
        metadata = without_running_turn(metadata)
        metadata.pop("execution_context", None)
        # The line's own pre-write binding comes back exactly as it was read: a
        # field it carried is restored, a field it did not carry is removed.
        for field in _LEGACY_BINDING_FIELDS:
            if legacy and field in legacy:
                metadata[field] = legacy[field]
            else:
                metadata.pop(field, None)
        rows[0] = json.dumps(metadata, ensure_ascii=False) + "\n"
        # Synced: the replacement carries every row of the conversation.
        rewrite_transcript(path, "".join(rows).encode("utf-8") + body if body else "".join(rows))
        # Under the lock, as every writer does, so the listing index and this
        # process's caches re-read the restored line.
        log._invalidate_cache(session_key)


@dataclass(frozen=True)
class ChannelCrew:
    """What a channel-bound Crew agent record starts a session with."""

    #: The kiro-cli agent mode the record runs (``agents.<name>.kiro_agent``).
    kiro_agent: str
    #: The record's own name, passed as ``crew_agent`` so member identity holds.
    crew_agent: str
    #: The record's workspace directory, anchored by the one placement rule.
    cwd: str

    def allocation_kwargs(self, *, with_cwd: bool) -> dict[str, Any]:
        """The ``get_or_create`` keyword arguments this binding supplies.

        Without *with_cwd* for a session the channel does not own: no cwd is passed, as
        that chat's folder is the dashboard's to set.
        """
        kwargs: dict[str, Any] = {"agent": self.kiro_agent, "crew_agent": self.crew_agent}
        if with_cwd:
            kwargs["cwd"] = self.cwd
        return kwargs


def resolve_channel_crew(name: str | None) -> ChannelCrew | None:
    """Resolve a channel's agent *name* to its Crew record's mode and workspace.

    Blocking (a config read when no live snapshot exists): call it off the loop.
    Returns ``None`` for an empty name, a name that is not a ``config.agents``
    key, or any failure to read the record, so the caller keeps its current
    behaviour rather than starting a session under a guess.
    """
    if not name:
        return None
    try:
        from kiro_crew.config import KiroCrewConfig, live
        from kiro_crew.config.loader import resolve_agent_bindings
        from kiro_crew.config.loader_locations import usable_workspace_dir_from_entry

        # The last APPLIED reload first, so a record created at runtime is seen
        # without a gateway restart (the cron resolver reads the same way).
        cfg = live.snapshot() or KiroCrewConfig.load()
        record = (getattr(cfg, "agents", None) or {}).get(name)
        if record is None:
            return None
        # validate_memory_files=False: only the mode is read here; the session's
        # own execution-context resolution validates its store later.
        bindings = resolve_agent_bindings(cfg, name, validate_memory_files=False)
        kiro_agent = bindings.kiro_agent or ""
        if not kiro_agent:
            return None
        # bindings.workspace_dir is the RAW configured value (the shipped default
        # is the relative "workspace"); as a provider cwd that would resolve
        # against the gateway process directory. workspace_dir_from_entry anchors
        # a relative dir under the data home and an unmapped name to the base
        # workspace directory, never another workspace's.
        ws_entry = (getattr(cfg, "workspaces", None) or {}).get(record.workspace or "")
        # A folder that is missing or sensitive falls back to the base workspace.
        cwd = str(usable_workspace_dir_from_entry(ws_entry, record.workspace or ""))
        return ChannelCrew(kiro_agent=kiro_agent, crew_agent=name, cwd=cwd)
    except Exception:
        logger.debug("channel agent %r: crew record not resolvable", name, exc_info=True)
        return None


def chat_runs_bot(session_key: str, bot: str, conversation_log: Any) -> bool:
    """Whether the dashboard chat *session_key* runs the Crew Bot *bot*. Blocking.

    Its execution record decides, as the chat's binder reads it: a member pick of *bot*
    runs it, any other pick does not, whatever a Bot is called. A chat with no record runs
    *bot* unless its transcript header marks its agent a template pick. A failed read
    answers ``False``, so the session starts as selected.
    """
    from kiro_crew.config import KiroCrewConfig, live
    from kiro_crew.execution_context import member_config_for_id, read_session_execution

    try:
        execution = read_session_execution(session_key)
        if execution is None:
            meta = conversation_log.get_metadata(session_key) if conversation_log else None
            return (meta or {}).get("agent_kind") != "template"
        if execution.selection_kind != "member":
            return False
        if execution.member_id is None:
            return bool(execution.selection_name == bot)
        name, _record = member_config_for_id(
            live.snapshot() or KiroCrewConfig.load(), execution.member_id
        )
    except Exception:
        logger.debug("linked chat %s: its agent pick is not readable", session_key, exc_info=True)
        return False
    return bool(name == bot)
