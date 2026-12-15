"""Firing hooks from outside the store: the global store accessors, the strict
on-disk read a store-less process uses, the informational tool-call fire and the
PreToolUse block gate with the names a matcher meets.

Composed onto ``kiro_crew.hooks``; see :mod:`kiro_crew.hook_runtime`.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.hooks import (
        _TOKEN_ALLOWED,
        HOOK_EVENT_PRE_TOOL_USE,
        HOOK_EVENT_SESSION_LANE_CHANGED,
        ScriptHook,
        ScriptHookStore,
        _context_matches,
        _global_script_hook_store,
        _lane_dispatch_tasks,
        logger,
        read_bytes_with_retry,
        redact_via_context,
        run_script_hook,
        sel,
        webhooks,
    )


def set_global_hook_store(store: ScriptHookStore) -> None:
    """Register the global script hook store."""
    global _global_script_hook_store
    _global_script_hook_store = store


def get_global_hook_store() -> ScriptHookStore | None:
    """Get the global script hook store, or None if not initialized."""
    return _global_script_hook_store


def persisted_hook_store() -> ScriptHookStore:
    """The registered hook store, or the Hooks page's saved hooks read from disk.

    A process that registers no store (the standalone ``kirocrew run`` task runner)
    still has the user's saved hooks in ``hooks.json``. A gate that read them as
    absent would let a covered call past a deny hook, so gates that must enforce
    them read this instead of :func:`get_global_hook_store`.

    Strict, unlike the store's own fail-soft load: a ``hooks.json`` that cannot be
    read or parsed, or that holds an entry the store could not load, raises, so a
    gate fails closed instead of reading a saved deny hook as absent.

    The file is read ONCE, under the same ``hooks.json.lock`` its writers hold, and
    that one snapshot is both validated and loaded, so an edit landing mid-read
    cannot pair one version's shape check with another version's hooks. Blocking
    I/O: an event-loop caller runs it in a worker thread.

    The read goes through :func:`kiro_crew.atomic_write.read_bytes_with_retry`,
    the helper the other saved-state readers use: on Windows a momentary
    share-deny hold on ``hooks.json`` (a foreign editor save, an AV or indexer
    scan) raises ``PermissionError``, and the retry rides out that window. The
    helper retries only ``PermissionError`` and only on Windows, so POSIX, a
    missing file and a parse failure raise straight through, and a hold that
    outlasts its budget raises so the gate fails closed. Both callers reach here
    off the event loop (via ``asyncio.to_thread``), so the retry runs in a worker
    thread and never sleeps the gateway loop.
    """
    store = get_global_hook_store()
    if store is not None:
        return store
    store = ScriptHookStore(load=False)
    if not store._path.exists():
        return store
    with webhooks.locked(store._path):
        data = json.loads(read_bytes_with_retry(store._path))
    hooks_data = data.get("hooks", []) if isinstance(data, dict) else None
    if not isinstance(hooks_data, list):
        raise ValueError(f"{store._path} does not hold a hooks list")
    store._load_data(data)
    if store._unparsed_hook_entries or len(store._hooks) != len(hooks_data):
        raise ValueError(f"{store._path} holds hooks that could not be loaded")
    return store


def hook_tool_input(
    raw_params: dict | None,
    display_input: str | None,
    *,
    mcp_server: str = "",
    tool_identity: str = "",
) -> dict | None:
    """The ``tool_input`` a PreToolUse hook's stdin payload carries, or ``None``.

    The invariant: the hook gets the params masked at least as much as the approval
    card's text. For a KAS sub-agent dispatch the card shows the agent and a cut task,
    and the hook gets the whole ``rawInput`` after the same masking (carried by
    ``dispatch_hooks.pre_tool_input``). Built from the call's STRUCTURED params
    (``AcpEvent.raw_tool_params``) when the event carries them: the params are dumped and
    redacted exactly as the tool-call parser builds the card's input text
    (``json.dumps(..., indent=2)``, then the tool-row scrub ``agent_sdk.tool_row_text`` over
    the whole text, once), in full whatever the owner's redaction setting. One pass over
    the whole text keeps every pairing a rule needs: an access-key ID beside its secret, a
    header name beside its token, a listed credential name beside its value. The loaded
    credential policy's own patterns (``redact_via_context``) then run over that same text;
    they only mask more, so the hook's text is masked at least as much as the card's. When the
    redacted text parses to an object, a last ``redact_via_context`` pass scans every string
    value and key in its nested dicts and lists. This catches credentials inside
    JSON file content whose quotes the dump escapes, without breaking the parsed
    object. When the text does not parse to an object (a mask replaced a number
    or covered JSON syntax, as an unterminated private-key block's does), the
    result is ``None`` and the hook gets no ``tool_input``. The display text is
    not used in its place: an edit's is the approval card's diff. The raw dict is
    the same source the built-in tool policy judges (``AcpEvent.shell_command``),
    read regardless of ``raw_params_trusted`` as that property reads it: the flag
    gates durable grants, not what a hook is told about the call.

    A Tool Search deferred call's envelope
    (:func:`kiro_crew.session_directive.deferred_call_arguments`) gives its inner
    ``arguments``, the object the server receives, taken from the redacted text,
    only when ``tool_id`` names the call the harness-written *mcp_server* and
    *tool_identity* resolved to (``server::tool`` or resource-v2 ``tool::server::tool``).

    Without structured params the already-redacted *display_input* is parsed;
    text that does not parse is logged, so the gap is visible in the
    log, and yields ``None``.
    """
    if isinstance(raw_params, dict):
        # circular import: the agent backend imports kiro_crew.hooks at load time.
        from kiro_crew.agent_sdk import tool_row_text
        from kiro_crew.security.redaction_switch import always_scan
        from kiro_crew.session_directive import deferred_call_arguments

        call = f"{mcp_server}::{tool_identity}"
        deferred = (
            bool(mcp_server and tool_identity)
            and deferred_call_arguments(raw_params) is not None
            and raw_params["tool_id"] in (call, f"tool::{call}")
        )
        try:
            dump = json.dumps(raw_params, indent=2)
        except (TypeError, ValueError, RecursionError):
            # The card renders such params as text that is not JSON either.
            return None

        # A hook is a sink no output seam lists: it reads the params redacted in
        # full, inside the dashboard turn's chat seam with the owner's redaction off
        # too (the Stop hook payload does the same).
        # The card's pass first, so every pairing a rule needs is intact; then the
        # loaded credential policy's own patterns over the same text, which only
        # masks more.
        with always_scan():
            whole = redact_via_context(tool_row_text(dump))
            try:
                parsed = json.loads(whole)
            except ValueError:
                return None
            if deferred and isinstance(parsed, dict):
                parsed = parsed.get("arguments")
            if not isinstance(parsed, dict):
                return None

            def redact_strings(value: object) -> object:
                if isinstance(value, str):
                    return redact_via_context(value)
                if isinstance(value, list):
                    return [redact_strings(item) for item in value]
                if isinstance(value, dict):
                    return {
                        redact_via_context(key): redact_strings(item) for key, item in value.items()
                    }
                return value

            return {redact_via_context(key): redact_strings(value) for key, value in parsed.items()}
    if not display_input:
        return None
    try:
        parsed = json.loads(display_input)
    except (ValueError, TypeError):
        logger.warning(
            "hook tool_input is not JSON after redaction; firing hooks without it",
            exc_info=True,
        )
        return None
    # The payload's ``tool_input`` is an object: params are a JSON object.
    return parsed if isinstance(parsed, dict) else None


async def fire_tool_hooks(
    hook_store: ScriptHookStore | None,
    event_title: str,
    event_tool_input: str | None = None,
    subagent_id: str | None = None,
    parent_session_key: str | None = None,
    agent_role: str | None = None,
    session_model: str | None = None,
    session_key: str | None = None,
    tool_match_names: Sequence[str] | None = None,
    raw_tool_params: dict | None = None,
) -> None:
    """Fire PreToolUse hooks for an EVENT_TOOL_CALL event.

    PostToolUse is NOT fired here because EVENT_TOOL_CALL is a notification
    that the tool is starting - the tool hasn't completed yet. PostToolUse
    should be fired on EVENT_TOOL_RESULT when available.

    Note: For EVENT_TOOL_CALL, hooks are informational only. The tool is
    already running (auto-approved by kiro-cli), so hook results cannot
    block execution. Hook scripts can log, audit, or trigger side effects.

    Optional ``subagent_id``, ``parent_session_key``, and ``agent_role`` are
    forwarded to the underlying hook_store so hook scripts can attribute
    tool calls to the specific agent/session that fired them. Callers in
    parent contexts (dashboard chat, generic LLM helpers) leave them as
    ``None``; subagent and taskrunner callers pass real values.
    ``session_model`` is forwarded the same way (``ScriptHookStore.fire``), and
    so is ``session_key``, the firing session's own key, which a channel turn
    passes so governance judges the run by that session. ``tool_match_names``,
    when given, are every name the call is known by
    (:func:`pre_tool_match_names`), so a matcher written as the canonical tool
    name meets a call whose title is prose; ``None`` keeps title matching.
    ``raw_tool_params`` is the call's structured params; the payload's
    ``tool_input`` is built from them when given (:func:`hook_tool_input`).
    """
    if hook_store is None:
        return
    tool_name = event_title or ""
    if tool_name.startswith("Running: "):
        tool_name = tool_name[9:]
    tool_input = hook_tool_input(raw_tool_params, event_tool_input)
    try:
        await hook_store.fire(
            HOOK_EVENT_PRE_TOOL_USE,
            tool_name=tool_name,
            tool_input=tool_input,
            subagent_id=subagent_id,
            parent_session_key=parent_session_key,
            agent_role=agent_role,
            session_model=session_model,
            session_key=session_key,
            tool_match_names=tool_match_names,
        )
    except Exception:
        logger.warning("PreToolUse hook error", exc_info=True)


def pre_tool_match_names(
    title: str,
    *,
    tool_identity: str = "",
    mcp_server: str = "",
    harness_tool_id: str = "",
) -> tuple[tuple[str, ...], tuple[str, ...] | None]:
    """The names a PreToolUse matcher meets for one call: ``(all, spec)``.

    *all* is every name the call is known by, for a Hooks-page hook: its *title*,
    its canonical *tool_identity* (written by the harness, never the model), the
    ``@server/tool`` and ``mcp__server__tool`` forms built from the trusted
    *mcp_server*, and the names the harness's own *harness_tool_id* stands for
    (:func:`kiro_crew.agent_sdk.spec_hooks.spec_hook_tool_names`). *spec* is the
    same without the title, for a spec hook, whose matcher names tools, plus the
    names kiro-cli's other matcher kinds meet (``@builtin``, ``@builtin/<name>``,
    ``@server``, ``@mcp`` and the tool tags,
    :func:`kiro_crew.agent_sdk.spec_hooks.spec_hook_kind_names`); ``None`` when the
    harness stated no id, so a spec hook keeps matching the title.
    """
    # circular import: spec_hooks imports kiro_crew.hooks at load time.
    from kiro_crew.agent_sdk.spec_hooks import (
        envelope_named_tool_id,
        spec_hook_kind_names,
        spec_hook_tool_names,
    )

    harness_names = spec_hook_tool_names(harness_tool_id) or ()
    trusted = [*harness_names, tool_identity]
    if mcp_server and tool_identity and envelope_named_tool_id(harness_tool_id):
        # On a harness whose ids come only from Crew's gate envelope, an MCP
        # server's tool is named by its MCP forms alone: its bare name
        # (``web_fetch`` on ``@docs/web_fetch``) is not the built-in a spec hook
        # written for ``web_fetch`` means.
        trusted = [*harness_names]
    if mcp_server and tool_identity:
        trusted += [f"@{mcp_server}/{tool_identity}", f"mcp__{mcp_server}__{tool_identity}"]
    every = tuple(dict.fromkeys(n for n in [title, *trusted] if n))
    spec: tuple[str, ...] | None = None
    if harness_names:
        named = [n for n in trusted if n]
        # kiro-cli's other matcher kinds (``@builtin``, ``@server``, the tags) go
        # last: the first name is the one a spec hook's stdin reports.
        named += spec_hook_kind_names(named, mcp_server=mcp_server)
        spec = tuple(dict.fromkeys(named))
    return every, spec


async def permission_pre_tool_block(
    hook_store: ScriptHookStore | None,
    spec_hooks: Sequence[ScriptHook],
    spec_hooks_cwd: str | None,
    event_title: str,
    event_tool_input: str | None = None,
    *,
    tool_identity: str = "",
    mcp_server: str = "",
    harness_tool_id: str = "",
    subagent_id: str | None = None,
    parent_session_key: str | None = None,
    agent_role: str | None = None,
    acp_session_id: str | None = None,
    session_key: str | None = None,
    raw_tool_params: dict | None = None,
    on_policy_refused: Callable[[], None] | None = None,
) -> str | None:
    """Run the PreToolUse hooks on a subagent, task-runner or channel permission request.

    The Hooks page's hooks run on every backend, as on the chat turn loop.
    *spec_hooks* are the agent spec's own, for a turn whose backend never receives
    them (see :func:`kiro_crew.agent_sdk.spec_hooks.turn_spec_hooks`), and empty
    where the harness runs them itself. On a backend that never receives them the
    projection turns every call a PreToolUse hook covers into a permission request,
    so the turn skips the informational tool-call fire: KAS sends a call's tool-call
    frame BEFORE its permission request, and every call a PreToolUse hook covers
    reaches this gate, so firing there too would run each hook twice. Returns why
    the call is blocked, or ``None``.

    A hook matcher is compared with every name the call is known by: its title
    (what the chat turn loop matches), its canonical *tool_identity*
    (``LLMEvent.tool_name``, written by the harness, never the model) and, for an
    MCP call, the ``@server/tool`` and ``mcp__server__tool`` forms built from the
    trusted *mcp_server* (``LLMEvent.mcp_server_name``). When the harness stated
    its own id for the call (*harness_tool_id*, KAS's ``_meta.kiro.toolId``), the
    names that id stands for join them
    (:func:`kiro_crew.agent_sdk.spec_hooks.spec_hook_tool_names`), so a ``web_fetch``
    hook meets KAS's "Fetch URL". A spec hook then matches those names and the
    trusted identity only, never the title, as on the chat turn loop.

    Blocks by the same rule the chat turn loop applies
    (:attr:`ScriptHookResult.pre_tool_blocks`): for a Hooks-page hook exit 2 is a
    delivered deny and any other nonzero exit is a gate with no verdict, which
    blocks; a spec hook blocks on exit 2, as on kiro-cli, and when a policy refused
    to run it, with the refusal as the reason. A fire
    that raises blocks. With no store registered in this process the saved
    Hooks-page hooks are read from disk (:func:`persisted_hook_store`), and saved
    hooks that cannot be read block. *acp_session_id* reaches the spec hooks only.

    *session_key* is the firing session's own key: a channel turn passes it, so
    the hooks' governance (``capabilities.script_hooks``) is judged by that
    session.
    The payload's ``tool_input`` is built from *raw_tool_params*, the call's
    structured params, when given (:func:`hook_tool_input`).

    *on_policy_refused*, when given, is called once, just before a block is
    returned, when the hook that blocks is one a policy refused to run
    (:attr:`ScriptHookResult.refused`). The returned reason cannot say so, and a
    cron run's verdict tells that setup fault apart from a hook's own verdict.
    """
    if hook_store is None:
        # No store registered in this process: the saved hooks still apply.
        try:
            # Off the loop: it reads and parses the whole saved file.
            hook_store = await asyncio.to_thread(persisted_hook_store)
        except Exception as exc:  # noqa: BLE001 - a gate with no verdict blocks
            logger.warning("saved PreToolUse hooks could not be read; blocking tool", exc_info=True)
            return f"saved PreToolUse hooks could not be read: {exc}"[:500]
    tool_name = event_title or ""
    if tool_name.startswith("Running: "):
        tool_name = tool_name[9:]
    match_names, spec_names = pre_tool_match_names(
        tool_name,
        tool_identity=tool_identity,
        mcp_server=mcp_server,
        harness_tool_id=harness_tool_id,
    )
    tool_input = hook_tool_input(
        raw_tool_params, event_tool_input, mcp_server=mcp_server, tool_identity=tool_identity
    )
    try:
        results = await hook_store.fire(
            HOOK_EVENT_PRE_TOOL_USE,
            tool_name=tool_name,
            tool_input=tool_input,
            subagent_id=subagent_id,
            parent_session_key=parent_session_key,
            agent_role=agent_role,
            session_key=session_key,
            extra_hooks=spec_hooks,
            extra_hooks_cwd=spec_hooks_cwd,
            extra_hooks_tool_names=spec_names,
            extra_hooks_tool_id=harness_tool_id or None,
            tool_match_names=match_names,
            acp_session_id=acp_session_id,
        )
    except Exception as exc:  # noqa: BLE001 - a gate with no verdict blocks
        logger.warning("PreToolUse hook fire failed; blocking tool", exc_info=True)
        return f"PreToolUse hook could not run: {exc}"[:500]
    for r in results:
        if r.exit_code == 0:
            continue
        if not r.pre_tool_blocks:
            # A spec hook that crashed or timed out: kiro-cli warns and runs the tool.
            logger.info(
                "Spec hook %s did not run cleanly (%s); tool allowed",
                r.hook_name,
                r.failure_detail,
            )
            continue
        if r.exit_code == 2 and not r.refused:
            # Imported here: this owner's module-level imports are inert for its
            # functions, which read kiro_crew.hooks globals (see hook_runtime).
            from kiro_crew.constants import HOOK_DENY_REASON_MAX_CHARS

            return f"{r.hook_name}: {r.stderr[:HOOK_DENY_REASON_MAX_CHARS] if r.stderr else 'hook denied'}"
        if r.refused and on_policy_refused is not None:
            on_policy_refused()
        return f"{r.hook_name}: {r.failure_detail}"
    return None


def _session_lane_matcher_context(added: Sequence[str], removed: Sequence[str]) -> str:
    """Build the direction-tagged matcher context for a lane transition.

    Grammar, which is this event's compatibility surface once a hook binds to it::

        added:<id>;  removed:<id>;

    Direction is in the grammar because the motivating case is "a session ENTERED
    Done", which an untagged context cannot express: a bare ``<id>`` matcher would
    fire on leaving the lane too. The trailing ``;`` stops a selector for a short id
    also matching every longer id it prefixes, and the leading ``:`` stops it matching
    an id it is a suffix of; neither bound is forgeable, because both characters are
    outside ``_TOKEN_ALLOWED``.

    An id the allowlist refuses is SKIPPED with a warning rather than escaped or
    rewritten: ``tags.json`` is persisted state a human can edit, and degrading
    matching for that one tag is better than splitting it into two tokens or forging
    the opposite direction.
    """
    parts: list[str] = []
    for direction, ids in (("added", added), ("removed", removed)):
        for tag_id in ids:
            if not isinstance(tag_id, str) or not _TOKEN_ALLOWED.match(tag_id):
                logger.warning(
                    "SessionLaneChanged: skipping unmatchable tag id %r in %s",
                    tag_id,
                    direction,
                )
                continue
            parts.append(f"{direction}:{tag_id};")
    return "  ".join(parts)


def _status_tag_ids(tag_ids: Sequence[object], tags_by_id: Mapping[str, object]) -> set[str]:
    """The subset of ``tag_ids`` that name a status tag, which is what a lane is.

    ``slot.tags`` holds tag IDS; the objects carrying the ``status`` field live in
    the live vocabulary, so an id has to be resolved before it can be classified.
    Plain truthiness of the stored ``status``, which is how the board itself reads it
    (the tag manager's toggle is ``!!t.status``): a stricter test would reclassify a
    hand-edited ``"status": "false"`` from a lane to an ordinary tag while the board
    still draws it as a column.

    An id absent from the vocabulary resolves to ``None`` and is therefore NOT a
    lane. That is right for a stale id on a slot, and it is the reason the tag-DELETE
    path cannot emit through here: by the time a deletion has stripped the id from
    every holder, the object it would have been classified by is already gone. That
    path is outside this change (see the RFC's write-surface table) and stays silent
    rather than firing a half-classified delta.
    """
    ids: set[str] = set()
    for tag_id in tag_ids:
        if not isinstance(tag_id, str) or not tag_id:
            continue
        tag = tags_by_id.get(tag_id)
        if isinstance(tag, dict) and tag.get("status"):
            ids.add(tag_id)
    return ids


def _lane_dispatch_is_permitted(request: object) -> tuple[bool, str, str]:
    """Whether this request may cause a lane dispatch, and who it came from.

    Returns ``(permitted, source, caller)``: the two identity strings travel with the
    verdict so the SEL row names the caller the decision was made about, rather than
    asserting a dashboard user for every outcome.

    Confines firing to the dashboard USER. An app-scoped caller reaches the tag routes
    through the ``chat_tag_assign`` MCP tool on behalf of an agent, and a hook firing
    under that identity would run the operator's command for a caller the operator
    never saw move the session.

    It is also why the RFC's remaining emit sites -- channel first-filing and the
    choke point -- are a deferral rather than a hole: they have no dashboard caller to
    check here, and a path that cannot be authorized cannot dispatch.
    """
    if request is None:
        return (False, "unattributed", "unattributed")
    app = getattr(request, "app", None)
    if app is None or not hasattr(app, "get"):
        return (False, "unattributed", "unattributed")
    state = app.get("state")
    if state is None:
        return (False, "unattributed", "unattributed")
    # Imported here rather than at module scope to keep the dashboard modules off
    # this module's import graph, and deliberately NOT inside a try: a wrong path
    # must raise rather than read as "not permitted", which no test asserting a
    # non-fire can tell apart from a correct denial.
    from kiro_crew.dashboard import token_auth as _auth
    from kiro_crew.dashboard.chat_tags_policy import slot_tag_write_principal

    # The SHARED enumeration the two tag routes already decide "is this the
    # person?" with, rather than an app-claim read of our own. An absent app claim
    # is NOT the person: a plain agent session reaches these routes over the
    # internal-secret transport with no app claim at all, and so does an admitted
    # crew-member principal. Keying on the app claim alone let an agent moving a
    # session run the operator's shell hooks -- the case this gate exists to
    # refuse -- and stamped the SEL row as a dashboard action. Deny-by-default on
    # identity: permitted only when the caller is POSITIVELY the person.
    request_app = _auth.effective_request_app(state, request)  # type: ignore[arg-type]
    non_person, source, caller = slot_tag_write_principal(
        request,  # type: ignore[arg-type]
        request_app,
        what="hooks.session_lane_changed",
    )[:3]
    return (not non_person, source or "unattributed", caller or "unattributed")


async def dispatch_session_lane_changed_bulk(
    moves: Sequence[tuple[str, Sequence[object], Sequence[object]]],
    *,
    tags_by_id: Mapping[str, object],
    session_keys: Mapping[str, str] | None = None,
    request: object = None,
) -> None:
    """Fire ``SessionLaneChanged`` for each slot whose STATUS tags actually changed.

    ``moves`` is ``(slot_key, tag_ids_before, tag_ids_after)`` per session -- IDS, the
    shape ``slot.tags`` actually holds -- and ``tags_by_id`` is a view of the live tag
    vocabulary the ids resolve through. Both callers pass one move today; the SEL row
    is per DECISION, so one ``log_api_access`` is written on either outcome and a host
    with no enabled subscriber writes none.

    Informational: a hook cannot veto. By the time this runs the write is applied and
    the drag has happened, so a veto would make the board unusable when a hook breaks
    rather than preventing anything. Callers must therefore invoke it only AFTER a
    successful persist -- a refused or rolled-back write never fires it.
    """
    store = get_global_hook_store()
    if store is None:
        return
    # ``list_all()``, not ``_hooks``: that attribute is a dict keyed by id, so
    # iterating it yields ID STRINGS and every ``h.enabled`` here would raise.
    hooks = [
        h for h in store.list_all() if h.enabled and h.event == HOOK_EVENT_SESSION_LANE_CHANGED
    ]
    # Zero is the default shipping state, and it costs nothing: with no enabled
    # subscriber there is no decision to record, so no SEL row is written either.
    if not hooks:
        return

    permitted, source, caller = _lane_dispatch_is_permitted(request)
    sel().log_api_access(
        caller=caller,
        operation="hooks.session_lane_changed",
        outcome="allowed" if permitted else "denied",
        source=source,
        resources=",".join(slot for slot, _, _ in moves),
    )
    if not permitted:
        return

    for slot_key, before, after in moves:
        prior = _status_tag_ids(before, tags_by_id)
        now = _status_tag_ids(after, tags_by_id)
        if prior == now:
            continue
        added = sorted(now - prior)
        removed = sorted(prior - now)
        # The fire gate compares the status-only sets, so the symmetric difference
        # here always holds at least one id. That is load-bearing rather than
        # incidental: a matcher is consulted only when the context is non-empty, so
        # an empty delta would skip filtering and run EVERY registered hook.
        context = _session_lane_matcher_context(added, removed)
        payload = {
            "hook_event_name": HOOK_EVENT_SESSION_LANE_CHANGED,
            "cwd": os.getcwd(),
            "slot": slot_key,
            # All three keys unconditionally, so a hook that always reads one never
            # KeyErrors on an addition-only or removal-only change.
            "added": added,
            "removed": removed,
        }
        # The firing session's own key, which ``run_script_hook`` resolves the
        # ``capabilities.script_hooks`` governance scope from. Omitting it resolved
        # the scope from an EMPTY key -- classified ``unknown`` -- so a profile that
        # disables script hooks for this session was bypassed rather than enforced.
        if session_keys and (session_key := session_keys.get(slot_key)):
            payload["session_key"] = session_key
        for hook in hooks:
            # Awaited inside the task, not here. ``_context_matches`` reaches
            # ``_bounded_pattern_search``, which runs a subprocess with a 2s
            # timeout for a regex matcher, so evaluating it on this path blocked
            # the gateway's event loop once per hook per lane change.
            # ``ScriptHookStore.fire`` moves the same call off the loop for the
            # same reason.
            task = asyncio.create_task(_run_one_lane_hook(hook, context, payload))
            _lane_dispatch_tasks.add(task)
            task.add_done_callback(_lane_dispatch_tasks.discard)


async def _run_one_lane_hook(hook: ScriptHook, context: str, payload: dict) -> None:
    """Match, run and PERSIST one lane hook, entirely off the request path.

    The matcher is evaluated here rather than at the dispatch site because a regex
    matcher spawns a subprocess with a 2s timeout, which on the request path blocks
    the gateway's single event loop.

    The persist is what makes a run survive a restart. ``run_script_hook`` mutates
    ``last_run``, ``last_status``, ``last_error`` and ``run_count`` on the hook
    object in memory; ``ScriptHookStore.fire`` follows its own runs with
    ``_persist_current``, and a dispatcher that calls ``run_script_hook`` directly
    has to do the same or the completed run is lost and the Hooks page restores the
    previous persisted values.
    """
    from kiro_crew.hook_scope import hook_in_scope, is_scoped

    # The moved session is the one in scope or not; no key names nobody, so a
    # scoped hook does not run.
    if is_scoped(hook) and not await asyncio.to_thread(
        hook_in_scope, hook, session_key=str(payload.get("session_key") or "")
    ):
        return
    if hook.matcher:
        matched = await asyncio.to_thread(
            _context_matches, hook.matcher, hook.matcher_mode, context
        )
        if not matched:
            return
    try:
        result = await run_script_hook(hook, context=context, hook_event=dict(payload))
        if result.exit_code not in (0, 2):
            # This path skips ScriptHookStore.fire, so it logs fire's failure WARNING itself.
            logger.warning("Hook %s (%s) failed: %s", hook.name, hook.event, result.failure_detail)
    finally:
        store = get_global_hook_store()
        if store is not None:
            # Off-loop, through the store's own seam, and failure-tolerant for the
            # reason that seam documents: losing this write loses bookkeeping, not
            # the hook set, so it must not turn a fired hook into an exception on a
            # task nobody awaits.
            try:
                await asyncio.to_thread(store._persist_current)
            except Exception:
                logger.debug("SessionLaneChanged: run bookkeeping not persisted", exc_info=True)
