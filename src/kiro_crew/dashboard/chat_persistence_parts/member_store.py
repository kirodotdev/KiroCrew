"""The private member-store assignment.

Pinning a restored or prewarmed session to its member's private memory store,
releasing a prewarmed session, the store-ownership check and the member identity
a restore resolves for a slot. Composed onto
:mod:`kiro_crew.dashboard.chat_persistence`; see this package's ``__init__``. New
member-store rules go here.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_persistence import (
        _DEFER_MEMBER_RESTORE,
        _SKIP_MEMBER_RESTORE,
        DashboardState,
        KiroCrewConfig,
        logger,
        named_store_or_empty,
        redact_log_via_context,
    )


def _pin_private_agent_assignment(
    session_key: str,
    agent: str,
    config: KiroCrewConfig,
    *,
    conversation_log=None,
    native_context: bool = False,
    authorized_store: str | None = None,
    memory_mode: str = "persistent",
    validate_only: bool = False,
    created_at: str = "",
) -> str:
    """Pin an authorized member selection, never a name recovered from history.

    Callers must authorize the owner's request or its session-control creation
    before using this helper. Restricted sessions cannot create persistent child
    sessions through aggregate controls. Legacy members keep declared V1 memory.

    ``authorized_store`` is passed through to :func:`_member_private_selection`,
    which owns both the store classification and that fence.
    """
    selected, store = _member_private_selection(agent, config, authorized_store=authorized_store)
    if not store:
        return ""
    from kiro_crew.execution_context import (  # noqa: F811
        bind_session_execution,
        read_session_execution,
        resolve_member_execution,
    )
    from kiro_crew.history import ConversationLog
    from kiro_crew.memory_stores import UnknownMemoryStore  # noqa: F811

    execution = resolve_member_execution(
        config, selected, memory_mode=memory_mode, validate_memory_files=False
    )
    log = conversation_log if conversation_log is not None else ConversationLog()
    # ``has_messages``, not ``has_log``: the transcript file already exists once
    # the slot's metadata (title, agent, model) was flushed, and an agent pick
    # on an empty chat must not read as "this chat has V1 history". It fails
    # closed: a transcript that exists but cannot be read is not provably
    # empty, so the member cannot change.
    previous = read_session_execution(session_key)
    if (
        previous is not None
        and previous.member_id is not None
        and previous.member_id != execution.member_id
    ):
        raise UnknownMemoryStore(
            "This conversation belongs to another member. Open a new conversation."
        )
    if previous is None or previous.member_id is None:
        try:
            has_history = native_context or log.has_messages(session_key)
        except OSError as exc:
            raise UnknownMemoryStore(
                "This conversation's transcript is unreadable, so its history cannot be "
                "verified; its member selection was not changed."
            ) from exc
        if has_history:
            raise UnknownMemoryStore(
                "This conversation retains its existing history. Open a new conversation to use this bot's memory."
            )
    if previous is not None:
        if previous.member_id == execution.member_id and previous.store == execution.store:
            execution = previous.with_mode(memory_mode)
        else:
            execution = execution.with_mode(previous.memory_mode)
    if validate_only:
        return store
    # Establishing, so it vouches. Every caller of this helper has already
    # authorized the owner's own request (see the docstring), and the store being
    # published is the one CONFIG resolves for the selected member: `execution`
    # comes from `resolve_member_execution`, and `previous` is reused above only
    # when its member AND store equal that config-resolved pair. So the vouched
    # store is never one the session's own record chose. Without the vouch, a
    # dashboard tab the owner bound to a member is published but unvouched, and
    # its own-store `session_create` is refused as `memory_delegation_denied`
    # ("this process holds no vouched identity for the caller") for its whole life.
    bind_session_execution(
        session_key,
        execution,
        replace_existing=previous is not None,
        expected=previous,
        vouch=True,
        created_at=created_at,
    )
    return store


def _member_private_selection(
    agent: str, config: KiroCrewConfig, *, authorized_store: str | None = None
) -> tuple[str, str]:
    """Resolve an explicit member choice without opening its learned database.

    The selection and prewarm-release paths share this classification. An
    optional captured store limits the choice to the caller's admitted routing.
    """
    # An empty name is the default TEMPLATE, which owns no member memory; it
    # is never read as the default crewmate alias.
    selected = agent
    if not selected or selected == "default":
        return "", ""
    store = getattr(config.agents.get(selected), "memory_store", "")
    if not isinstance(store, str) or not store:
        return "", ""
    if authorized_store is not None and named_store_or_empty(store) != named_store_or_empty(
        authorized_store
    ):
        return "", ""
    record = config.memory_stores.get(store)
    if record is None or record.memory_version != 2:
        return "", ""
    return selected, store


async def release_prewarmed_session(
    state: DashboardState, session_key: str, agent: str, config: KiroCrewConfig
) -> bool:
    """Drop a speculative pre-warm's resume pointer before member context capture.

    ``session.eager_spawn`` is on by default, so opening a new chat pre-creates
    a session for it while the chat is still on the default agent. That
    allocation publishes the ACP session id into ``SessionMap``, and the agent
    switch's own reset preserves the persistence entry
    (``SessionManager.reset`` clears the SID only when a live session is still
    registered). Read as a live or resumable runtime, that surviving pointer
    stands for V1 context the transcript does not show -- but on a chat the
    user has never sent a message in there is no such context, and the member choice
    the owner asked for is refused for a runtime nobody is using.

    The pointer is discarded rather than ignored, so the invariant the guard
    protects is satisfied in fact: nothing can resume the default agent's
    pre-warmed process into the member context, and the first member
    turn cold-starts under the store it validated. Returns whether a pointer
    was dropped.

    Every condition fails CLOSED, because a wrong "yes" here throws away a
    conversation the user can still resume:

    * a pick that is not a private V2 member keeps its pre-warm — a V1 chat
      has nothing to grant and must not lose its resumable session;
    * a live provider means the caller has not torn its session down, so this
      is not the settled post-reset window this helper is written for;
    * any transcript row, or a transcript that cannot be read at all, means
      the chat is not provably empty. That is the same probe, and the same
      unreadable-is-not-empty rule, that :func:`_pin_private_agent_assignment`
      applies before it grants.

    Ordered cheapest-first, and the no-pointer case returns before the
    transcript read: a chat with nothing to drop must not pay a file read or a
    map write on every private pick.
    """
    if not _member_private_selection(agent, config)[1]:
        return False
    sessions = getattr(state, "sessions", None)
    log = state.conversation_log
    if sessions is None or log is None:
        return False
    if not sessions.resumable_sid(session_key):
        return False
    if sessions.get_provider(session_key) is not None:
        return False
    try:
        if await asyncio.to_thread(log.has_messages, session_key):
            return False
    except OSError:
        return False
    return bool(await asyncio.to_thread(sessions.forget_conversation, session_key))


def member_store_ownership_holds(config: KiroCrewConfig, member: str, entry_store: str) -> bool:
    """Whether *member* still privately owns *entry_store* according to *config*.

    The one spelling of that question, shared by the reopen path in
    ``handlers/members_thread.py`` and the grant below, so the check that returns a
    thread and the check that publishes authority over it cannot drift apart.

    :func:`require_member_memory_store` answers identity -- the member exists,
    its store resolves, nothing else owns that store, and the store's own
    recorded identity matches the member's immutable id -- and comparing its
    answer with *entry_store* is the continuity check: a member repointed while
    the request waited owns something other than what the caller decided about. It is
    deliberately blind to the record's ``owner_member`` NAME, which is what
    :func:`session_control._store_is_member_owned` authorizes admission on, so
    that field is compared here too: a reopen tolerating a stale name would
    serve a thread the admission gate refuses.

    Blocking: the identity check reads the store's database, so call it in a
    thread.
    """
    from kiro_crew.memory_stores import (  # noqa: F811
        UnknownMemoryStore,
        require_member_memory_store,
    )

    try:
        if require_member_memory_store(config, member) != entry_store:
            return False
    except UnknownMemoryStore:
        return False
    record = config.memory_stores.get(entry_store)
    return record is not None and record.owner_member == member


def _missing_member_database_repair(config: KiroCrewConfig, member: str, store: str):
    """The repair for *member*'s own store whose ``memory.db`` is gone, or ``None``.

    A user who deletes ``memory.db`` to wipe a Bot's memory otherwise loses the
    Bot's chat for good. Only that one case is repairable: the config must bind
    *store* to *member* alone, by name and by immutable id, the store directory
    must be a real directory, nothing may sit at the database path, and every
    SQLite side file left there (``-wal``, ``-shm``, ``-journal``) must be a
    regular file, not a link. Anything else returns ``None`` and callers keep
    refusing.

    Returns ``(member_id, database, side_files)``. Read-only. Blocking IO.
    """
    import os
    import stat

    from kiro_crew.execution_context import member_config_for_id
    from kiro_crew.memory_stores import MEMORY_DB_FILE, _named_store_dir

    agent = config.agents.get(member)
    record = config.memory_stores.get(store)
    if agent is None or record is None or record.memory_version != 2:
        return None
    member_id = agent.member_id
    if (
        not member_id
        or agent.memory_store != store
        or record.owner_member_id != member_id
        or record.owner_member != member
        or sum(other.memory_store == store for other in config.agents.values()) != 1
    ):
        return None
    try:
        if member_config_for_id(config, member_id)[0] != member:
            return None
        directory = _named_store_dir(store)
        if not stat.S_ISDIR(directory.lstat().st_mode):
            return None
        database = directory / MEMORY_DB_FILE
        if os.path.lexists(database):
            return None
        side_files = []
        for suffix in ("-wal", "-shm", "-journal"):
            side = directory / f"{MEMORY_DB_FILE}{suffix}"
            try:
                mode = side.lstat().st_mode
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(mode):
                return None
            side_files.append(side)
    except (OSError, ValueError):
        return None
    return member_id, database, side_files


def _recreate_missing_member_database(config: KiroCrewConfig, member: str, store: str) -> bool:
    """Give *member*'s own store a new empty database when its file is gone.

    Acts only when :func:`_missing_member_database_repair` finds the case
    repairable. Side files left behind by the deleted database hold nothing
    usable without it, and a stale WAL could be replayed into the new file, so
    each is renamed aside to ``<name>.orphaned-<ns>``, never deleted. The new
    database carries the same member and store identity normal creation writes,
    created exclusively with owner-only permissions. Call with the memory-store
    namespace lock held. Blocking IO.
    """
    import os
    import time
    from uuid import uuid4

    from kiro_crew.atomic_write import fsync_dir
    from kiro_crew.member_memory_backup import StoresInUse, hold_stores_for_replace
    from kiro_crew.memory_stores import UnknownMemoryStore, memory_stores_root
    from kiro_crew.vector_memory import create_member_database, sqlite3

    repair = _missing_member_database_repair(config, member, store)
    if repair is None:
        return False
    try:
        with hold_stores_for_replace(memory_stores_root(), [store]):
            # Closing SQLite can change its side files; validate them again under admission.
            repair = _missing_member_database_repair(config, member, store)
            if repair is None:
                return False
            member_id, database, side_files = repair
            stamp = time.time_ns()
            for side in side_files:
                os.replace(side, side.with_name(f"{side.name}.orphaned-{stamp}"))
            temporary = database.with_name(f"{database.name}.repair-{uuid4().hex}")
            try:
                create_member_database(temporary, member_id=member_id, store_id=store)
                db = sqlite3.connect(temporary, isolation_level=None)
                try:
                    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    db.execute("PRAGMA journal_mode=DELETE")
                finally:
                    db.close()
                # Never publish a main file whose committed pages still live in a side file.
                if any(
                    os.path.lexists(temporary.with_name(temporary.name + suffix))
                    for suffix in ("-wal", "-shm", "-journal")
                ):
                    raise OSError("Recreated memory database still has SQLite side files")
                # Windows refuses fsync on a read-only handle (EBADF).
                fd = os.open(temporary, os.O_RDWR)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
                fsync_dir(database.parent)
                os.replace(temporary, database)
                fsync_dir(database.parent)
            except BaseException:
                for suffix in ("", "-wal", "-shm", "-journal"):
                    try:
                        os.unlink(temporary.with_name(temporary.name + suffix))
                    except FileNotFoundError:
                        pass
                raise
    except StoresInUse as exc:
        raise UnknownMemoryStore(
            "The Bot's memory is still open in another process; "
            "stop that process and restart to apply the repair"
        ) from exc
    logger.warning(
        "Bot %r's private memory database was missing; created a new empty one "
        "(%d leftover side file(s) moved aside)",
        member,
        len(side_files),
    )
    return True


def _notify_member_memory_recreated(
    state: DashboardState, member: str, store: str, backup: str | None
) -> None:
    """Put one bell note saying *member*'s memory was not found and starts empty.

    The repair above runs on a missing ``memory.db`` whatever made it go, a
    rename or a lost file as well as a deliberate wipe, so the user is told and
    shown how to bring the old memory back from *backup*, the newest one taken
    before the repair, already quoted for the user's shell. Never raises.
    """
    # Function-local, as this part's other imports are: a composed part runs on the
    # facade's globals, so a module-scope import here would not be visible to it.
    from urllib.parse import quote

    if backup is not None:
        restore = (
            "To bring its memory back, run `kirocrew memory restore --store "
            f"{store} --from {backup}` and restart Kiro Crew"
        )
    else:
        restore = "No backup of its memory could be found"
    try:
        state.notify(
            "agent",
            "A Bot's memory was not found",
            f"The memory of {member} was not found (memory_stores/{store}/memory.db), so "
            f"{member} now starts from an empty memory. {restore}; if you moved the file "
            "yourself, stop Kiro Crew and put it back in place of the new one.",
            url=f"/members?member={quote(member, safe='')}",
            waits_on_person=True,
        )
    except Exception:  # noqa: BLE001 - the repair stands; the log line still says it
        logger.warning("memory-recreated bell note failed for %r", member, exc_info=True)


async def pin_private_agent_store(
    state: DashboardState,
    session_key: str,
    agent: str,
    config: KiroCrewConfig,
    *,
    memory_mode: str = "persistent",
    validate_only: bool = False,
    created_at: str = "",
) -> str:
    """Pin one dashboard selection from current private ownership off the loop.

    *created_at* is the creation time a record this pin creates carries (the slot's
    ``created_at_for_new_record``).

    ``native_context`` is whether the session already has a live or resumable
    provider: such a session carries V1 context no transcript row shows yet.
    Callers snapshot the slot before awaiting and re-compare afterwards.

    Every selection is resolved and published from config read under the store
    namespace lock, and that lock is held through immutable binding publication,
    so member deletion, recreation, and store retirement cannot land between
    validation and publication. The request-entry member/store pair is kept only
    to compare against: a selection whose privateness or store changed while the
    request waited is refused rather than published, in either direction. A
    grant downgraded to non-private would write member content to the shared
    store, and one upgraded to private would publish authority the caller never
    asked for. This wrapper deliberately does not take the async config lock:
    callers may already hold a slot lock, while config writers serialize private
    ownership changes through the namespace lock.
    """
    selected = agent
    _entry_selected, entry_store = _member_private_selection(selected, config)
    native_context = state.sessions.get_provider(session_key) is not None or bool(
        state.sessions.resumable_sid(session_key)
    )

    from kiro_crew.memory_stores import (  # noqa: F811
        UnknownMemoryStore,
        memory_store_namespace_lock,
        require_member_memory_store,
    )

    if (
        entry_store
        and await asyncio.to_thread(_missing_member_database_repair, config, selected, entry_store)
        is not None
    ):
        from kiro_crew.context import release_cached_memory_store

        # Evict before namespace admission: context cache readers take these locks
        # in the opposite order. POSIX use admission still refuses a reopened store.
        await asyncio.to_thread(release_cached_memory_store, entry_store)

    changed = (
        f"Bot {selected!r} changed during private memory assignment; "
        "no private memory was granted"
    )
    loop = asyncio.get_running_loop()

    @memory_store_namespace_lock()
    def pin_current_assignment() -> str:
        current = KiroCrewConfig.load()
        # The classification the selection path already uses, asked of current
        # config: an empty store means the selection is not private, so one
        # comparison covers both a changed store and a changed privateness.
        _current_selected, current_store = _member_private_selection(selected, current)
        if current_store != entry_store:
            raise UnknownMemoryStore(changed)
        if current_store:
            # Same store at entry and now, so nothing changed: a store that still
            # fails its identity check is broken, and the refusal names why
            # instead of reporting a change that never happened.
            try:
                try:
                    require_member_memory_store(current, selected)
                except UnknownMemoryStore:
                    from kiro_crew import memory_backup
                    from kiro_crew.shell_quoting import shell_quoted

                    # Found before the repair, off the loop: once the empty replacement
                    # exists, a backup pass can snapshot it and that empty snapshot
                    # would be the newest.
                    try:
                        found = memory_backup.newest_backup(current_store)
                    except Exception:  # noqa: BLE001 - the note goes out without a name
                        found = None
                    if not _recreate_missing_member_database(current, selected, current_store):
                        raise
                    backup = None if found is None else shell_quoted(found)
                    # Scheduled from the worker, so a caller cancelled mid-hop still tells
                    # the user, and so does a pin that then refuses.
                    try:
                        loop.call_soon_threadsafe(
                            _notify_member_memory_recreated,
                            state,
                            selected,
                            current_store,
                            backup,
                        )
                    except RuntimeError:
                        logger.warning("memory-recreated bell note lost: event loop closed")
                    require_member_memory_store(current, selected)
            except UnknownMemoryStore as exc:
                raise UnknownMemoryStore(
                    f"Bot {selected!r}'s private memory cannot be opened: {exc}; "
                    "no private memory was granted"
                ) from exc
        if current_store and not member_store_ownership_holds(current, selected, current_store):
            raise UnknownMemoryStore(changed)
        return _pin_private_agent_assignment(
            session_key,
            selected,
            current,
            conversation_log=state.conversation_log,
            native_context=native_context,
            memory_mode=memory_mode,
            validate_only=validate_only,
            created_at=created_at,
        )

    return await asyncio.to_thread(pin_current_assignment)


def _member_restore_identity(slot_name: str) -> tuple[str, str] | None:
    """Resolve a member slot's restore identity from its binding.

    Returns ``None`` for ordinary keys (caller restores normally),
    ``(member, "member")`` when ``dm.json`` names a dispatchable crew,
    :data:`_DEFER_MEMBER_RESTORE` when an intact binding names a crewmate id the
    config did not resolve, and :data:`_SKIP_MEMBER_RESTORE` when the key has no
    binding or its stored member name cannot be dispatched. The BINDING is the authority — transcript
    metadata lives in the same operator-editable JSONL it would otherwise re-pin
    from, so it is never consulted for a member key's agent or mode.
    """
    # Function-local ON PURPOSE: kiro_crew.members imports kiro_crew.artifacts
    # (slugify), and importing that at module scope closes the
    # artifacts -> ... -> webhooks -> validation -> artifacts cycle when this
    # module is imported outside the dashboard handler tree.
    from kiro_crew import members as members_mod

    prefix = members_mod.DM_SLOT_KEY_PREFIX
    if not slot_name.startswith(prefix):
        return None
    binding = members_mod.read_dm_binding_for_slot(slot_name)
    member = (binding or {}).get("member", "")
    if binding is None and members_mod.dm_binding_depends_on_config(slot_name):
        # The binding is intact; the config read found no crewmate with its id.
        # That answer can change with the next config write, so the thread is
        # kept for a later pass rather than dropped for the life of the process.
        logger.warning(
            "restore: member slot %r names a crewmate the Crew config did not "
            "resolve; keeping it for a later restore",
            redact_log_via_context(slot_name),
        )
        return _DEFER_MEMBER_RESTORE
    if not members_mod.is_dispatchable_member_name(member):
        logger.warning(
            "restore: member slot %r has no dispatchable dm binding; leaving it "
            "unpublished until the Bot config or binding is repaired",
            redact_log_via_context(slot_name),
        )
        return _SKIP_MEMBER_RESTORE
    return member, members_mod.DM_SLOT_MODE
