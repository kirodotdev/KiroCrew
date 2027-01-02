"""The lesson routes: ``POST``, ``PATCH``, ``DELETE`` and ``GET /api/lessons``.

Each route resolves the lesson store its caller may reach, then writes, re-tiers,
deletes or pages the lessons there; the create path embeds the rule within a bounded wait
and hands the contradiction sweep to :mod:`.cron_lesson_supersede`.

Served through :mod:`kiro_crew.dashboard.handlers.cron`, which callers and tests import and patch; this module
never imports it.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import threading
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.memory_sections import memory_writes_off_key
from kiro_crew.context import ContextBuilder
from kiro_crew.dashboard.handlers.cron_caller_session import _recognize_session
from kiro_crew.dashboard.handlers.cron_lesson_agent_profile import _agent_memory_writes_refusal
from kiro_crew.dashboard.handlers.cron_lesson_supersede import (
    _candidate_sweepable_source,
    _resolve_and_supersede,
)
from kiro_crew.dashboard.handlers.cron_shared import _sel
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.history import is_incognito_transcript
from kiro_crew.lesson_events import (
    LESSON_REMOVED,
    LESSON_SOURCE_USER,
    LESSON_UPDATED,
    emit_lessons_changed,
    lesson_write_action,
)
from kiro_crew.lesson_validation import (
    LESSON_APPLIES_ON_TOPIC,
    LESSON_APPLIES_UNSTATED,
    LESSON_APPLIES_VALUES,
    LESSON_REFUSED_AT_CAPACITY,
)
from kiro_crew.lesson_validation import authored_lesson_applies as _authored_lesson_applies
from kiro_crew.lesson_validation import (
    contains_volatile_lesson_fact,
)
from kiro_crew.project_scope import (
    canonical_scope,
    scope_is_admissible,
    scope_selector_is_inadmissible,
)
from kiro_crew.security import refuses
from kiro_crew.validation import (
    ALLOWED_LESSON_SCOPES,
    LEARN_ADD_SCHEMA,
    LEARN_UPDATE_SCHEMA,
    LESSON_LIST_LIMIT,
    LESSON_LIST_LIMIT_MAX,
    WORKSPACE_NAME_RE,
    ValidationError,
    clamp_query_offset,
    normalize_lesson_category,
    validate_tool_args,
)

from ._shared import (
    _blocks_reads_session,
    _get_active_workspace,
    _get_lessons,
    _get_memory,
    _is_restricted_session,
    _redact_memory_field,
    closed_dashboard_session_blocks_reads,
    guard_owner_surface_routes,
    read_bounded_json,
    require_owner_for_dashboard_caller,
    resolve_lesson_memory_store,
)

if TYPE_CHECKING:
    from kiro_crew.learn import Lesson, LessonStore

logger = logging.getLogger("kiro_crew.dashboard.handlers.cron")


# Budget for embedding a submitted lesson rule before it is written. The shared
# inference thread serves one job at a time and cannot preempt a running one, so
# a short rule can wait behind a long prompt embed for longer than the embedder's
# own default wait -- which equals the MCP client's read timeout
# (``mcp_core._post``), so the write was never reached. Well under that timeout,
# so an expired embed still leaves time to write the row with a NULL vector for
# the standing repair sweep to fill.
_LESSON_EMBED_DEADLINE_SECS = 5.0


def _embed_lesson_bounded(vs: Any, rule: str) -> list[float] | None:
    """Embed *rule* for a lesson write within ``_LESSON_EMBED_DEADLINE_SECS``.

    Synchronous; run it via ``asyncio.to_thread``. Returns ``None`` when the
    embed could not finish in time, the same value as any other unavailable
    embedding, so the caller writes the lesson without a vector.
    """
    from kiro_crew.embeddings import PRIORITY_NORMAL, EmbeddingWork, embedding_work

    inherited = embedding_work.get()
    deadline = time.monotonic() + _LESSON_EMBED_DEADLINE_SECS
    if inherited is not None:
        deadline = min(deadline, inherited.deadline)
    work = EmbeddingWork(
        deadline=deadline,
        cancelled=inherited.cancelled if inherited is not None else threading.Event(),
        priority=PRIORITY_NORMAL,
    )
    token = embedding_work.set(work)
    try:
        return vs.embed_lesson(rule)
    finally:
        embedding_work.reset(token)


def _candidate_applies(candidate: object) -> str:
    """The authored tier of a contradiction candidate, or ``unstated``.

    The candidate rows this sweep receives are shaped by
    ``find_contradiction_candidates``, so the tier may arrive already decoded or
    still inside ``value_json``. Both are read, and anything unreadable answers
    ``unstated`` -- the protected side, so a row this cannot classify is never
    deleted by a finding.
    """
    if not isinstance(candidate, dict):
        return LESSON_APPLIES_UNSTATED
    direct = candidate.get("applies")
    if isinstance(direct, str) and direct.strip().lower() in LESSON_APPLIES_VALUES:
        return direct.strip().lower()
    raw = candidate.get("value_json")
    if isinstance(raw, str):
        try:
            decoded = json.loads(raw)
        except (TypeError, ValueError):
            return LESSON_APPLIES_UNSTATED
        if isinstance(decoded, dict):
            nested = decoded.get("applies")
            if isinstance(nested, str) and nested.strip().lower() in LESSON_APPLIES_VALUES:
                return nested.strip().lower()
    return LESSON_APPLIES_UNSTATED


def _lesson_jsonl_store(
    state: DashboardState,
    silo: str,
    scope: str = "global",
    workspace: str | None = None,
    session_key: str = "",
) -> LessonStore:
    """Return only a V1 JSONL learning tier using the recorded store binding.

    Member V2 callers use their SQLite handle even when it contains no lessons.
    Workspace selection applies only to Global V1, preserving its existing
    global/workspace fallback and list union. A workspace-scoped write that
    names no workspace resolves to the REQUESTING session's workspace
    (*session_key*), never to another session's.
    """
    if silo:
        return ContextBuilder.get_lessons_for(memory_store=silo)
    if scope == "workspace":
        return _get_lessons(state, workspace, session_key=session_key)
    return state.lessons


def _is_operator_browser(request: web.Request, session_key: str) -> bool:
    """The operator's own browser surface: no slot key, positively the dashboard user.

    Only it may name any workspace on the lesson list and write; every other
    caller is held to its own slot's workspace.
    """
    return session_key in ("", "dashboard:ui") and request.get("is_dashboard_user") is True


def _load_workspace_lessons(state: DashboardState, workspace: str) -> list[Lesson]:
    """Every row in *workspace*'s JSONL lessons file."""
    return _get_lessons(state, workspace).load_all()


async def _prepare_member_lesson_store(store: str) -> web.Response | None:
    """Prepare a named store before synchronous lesson readers can borrow a handle.

    Every named store is prepared, V1 included: ``get_memory_for`` attaches only a
    handle some caller already opened, so after a restart an unprepared V1 store
    would lend a ``None`` handle and the route would list the empty JSONL tier
    instead of the lessons in its ``memory.db``. Every other reader (chat,
    subagent, workflow, consolidation, task runner) prepares first, and so does
    this route.

    Only V2 refuses with 503 when it cannot be opened. ``ensure_store`` answers
    ``None`` for a V1 store it could not prepare (it logs why), which keeps that
    store's markdown/keyword fallback.
    """
    # The member database is opened through the shim, so its errors are the shim's
    # classes; the stdlib ``sqlite3.Error`` would let them escape as a 500.
    from kiro_crew._sqlite_compat import sqlite3
    from kiro_crew.memory_stores import memory_store_version

    try:
        if store:
            prepared = await ContextBuilder.ensure_store(store)
            if prepared is None and await asyncio.to_thread(memory_store_version, store) == 2:
                raise ValueError("Member memory database is unavailable")
    except (ValueError, OSError, sqlite3.Error) as exc:
        return web.json_response({"error": str(exc), "code": "store_unavailable"}, status=503)
    return None


async def _surface_lesson_saved(
    request: web.Request,
    state: DashboardState,
    sk: str,
    rule: str,
    outcome: str,
    key: str | None = None,
    store: str = "",
) -> None:
    """Draw a lesson the AGENT just saved in the conversation it saved it from.

    Only the MCP ``learn_add`` path qualifies: it is the one caller that posts with
    the internal secret, and a person pressing the Memory tab's Add (``dashboard:ui``)
    needs no note about their own click. A key that maps to no live slot -- a
    sub-agent, a cron or workflow turn, a channel thread -- has no chat to draw in,
    so it is skipped. Best effort: the write already happened and a failure here
    must never change the route's answer.
    """
    try:
        if request.get("internal_auth") is not True or not sk or sk == "dashboard:ui":
            return
        from kiro_crew.dashboard import chat_cards
        from kiro_crew.dashboard.session_control import caller_slot_key

        slot_key = caller_slot_key(state, sk)
        if not slot_key:
            return
        await chat_cards.load_conversation_window(state, {"slot_key": slot_key})
        chat_cards.record_lesson_saved(state, slot_key, rule, outcome, key=key, store=store)
    except Exception:
        logger.warning("could not draw a saved lesson in its conversation", exc_info=True)


def _parse_lesson_replaces(raw: object) -> tuple[str, str] | web.Response | None:
    """The ``replaces`` selector of an edit as ``(rule, repo_scope)``, or None when absent.

    ``repo_scope`` is the ``DELETE /api/lessons`` selector: ``""`` names the global
    row, a fragment a scoped one. Refused (400) unless both are strings, the rule is
    not blank and the scope is one the write surface would accept.
    """
    if raw is None:
        return None
    rule = raw.get("rule") if isinstance(raw, dict) else None
    scope = raw.get("repo_scope", "") if isinstance(raw, dict) else None
    if not isinstance(rule, str) or not rule.strip() or not isinstance(scope, str):
        return web.json_response(
            {"error": "replaces needs a rule and a repo_scope string", "code": "replaces_invalid"},
            status=400,
        )
    if scope_selector_is_inadmissible(scope):
        return web.json_response(
            {"error": "repo_scope does not name a usable scope", "code": "repo_scope_inadmissible"},
            status=400,
        )
    return rule, scope


def _vector_tier_populated(vs: Any) -> bool:
    """Whether ``GET /api/lessons`` reads this V1 vector store rather than its JSONL fallback."""
    return vs.count_lessons() > 0 and vs.has_any_decodable_lesson()


def _lesson_replace_refusal(reason: str) -> web.Response:
    """An edit that wrote nothing, in the route's usual refusal shape."""
    return web.json_response(
        {"ok": False, "outcome": "refused", "reason": reason, "superseded": []}
    )


async def api_lessons_create(request: web.Request) -> web.Response:
    """POST /api/lessons — add a lesson (vector store or JSONL fallback)."""
    from kiro_crew.learn import Lesson, lesson_contains_injection  # noqa: F811
    from kiro_crew.vector_memory_runtime.write_outcomes import SemanticRejectCode

    denied = await require_owner_for_dashboard_caller(request, "lessons.create")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    # Default cap: lesson fields are short strings (MAX_SHORT_STRING-bounded).
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    # Block lesson writes from restricted (incognito/temporary/guest) sessions.
    sk = request.headers.get("X-Session-Key", "")
    refusal = await _recognize_session(
        state,
        sk,
        "learn_add",
        blocks_persisted_mode=is_incognito_transcript,
        memory_route=True,
        memory_write=True,
    )
    if refusal is not None:
        return refusal
    if _is_restricted_session(state, request):
        sk = request.headers.get("X-Session-Key", "")
        logger.warning("Blocked learn_add from restricted session %s", sk)
        _sel().log_api_access(
            caller=sk,
            operation="learn_add",
            outcome="denied",
            source="dashboard",
            resources="restricted_session_block",
            error="Memory writes are not allowed in this session mode.",
        )
        return web.json_response(
            {"error": "Memory writes are not allowed in this session mode."},
            status=403,
        )
    # Global persistence switch (memory.persistence_enabled) and the
    # writes-only switch (memory.writes_enabled).
    # Enforced on the route rather than in the learn_add MCP handler so every
    # transport that posts here (MCP tool, dashboard, direct HTTP) is covered
    # by the one check. Reads and deletions stay available — the right to
    # forget survives the switch. The load reads the config file, so it runs off
    # the event loop.
    writes_off = memory_writes_off_key((await asyncio.to_thread(KiroCrewConfig.load)).memory)
    if writes_off is not None:
        code = (
            "persistence_disabled"
            if writes_off == "memory.persistence_enabled"
            else "writes_disabled"
        )
        _sel().log_api_access(
            caller=sk,
            operation="learn_add",
            outcome="denied",
            source="dashboard",
            resources=code,
            error=f"Persistent memory writes are disabled ({writes_off}).",
        )
        return web.json_response(
            {
                "error": "Lesson was NOT saved: persistent memory writes are disabled "
                f"({writes_off} is false). Re-enable them with "
                f"`kirocrew config set {writes_off} true` to save "
                "lessons again.",
                "code": code,
            },
            status=403,
        )
    refusal = await _agent_memory_writes_refusal(state, sk, "learn_add")
    if refusal is not None:
        return refusal
    # Validate body fields against the SAME schema the learn_add MCP tool uses
    # (LEARN_ADD_SCHEMA), so REST and tool paths share one source of truth:
    # rule must be a string (bounded to MAX_SHORT_STRING), category/scope are
    # enum-restricted, workspace is pattern-checked. A non-string
    # rule (array/dict) would otherwise raise AttributeError on .strip() -> HTTP 500, and
    # category/length would be unbounded. Only schema-known keys are validated so
    # unrelated body fields don't trip unknown-field rejection.
    known = {f.name for f in LEARN_ADD_SCHEMA.fields}
    fields = {k: v for k, v in body.items() if k in known}
    # An edit keeps its row's stored category, so the listed one only labels the
    # change notice and audit record; one outside the enum is clamped, not refused.
    if body.get("replaces") is not None and "category" in fields:
        fields["category"] = normalize_lesson_category(fields["category"], strict=True)
    try:
        cleaned = validate_tool_args(fields, LEARN_ADD_SCHEMA)
    except ValidationError as exc:
        return web.json_response({"error": str(exc), "code": "validation_error"}, status=400)
    rule = cleaned["rule"]
    if not rule:
        return web.json_response({"error": "rule is required"}, status=400)
    category = cleaned.get("category", "knowledge")
    scope = cleaned.get("scope", "global")
    # LEARN_ADD_SCHEMA accepts and validates ``negative``, but both write paths
    # below discarded it -- write_lesson got a literal None and the JSONL Lesson
    # omitted the kwarg -- so every NOT-clause sent to this route, from the
    # learn_add MCP tool, the dashboard, or the CLI, was silently lost.
    negative = cleaned.get("negative") or None
    # Restricts the lesson to one repository; absent means it applies everywhere.
    # Both write paths carry it, so the JSONL fallback store gates identically to
    # the vector store rather than injecting a scoped lesson the other withholds.
    repo_scope = cleaned.get("repo_scope") or None
    # Which startup tier this correction belongs to, as STATED by the caller (the
    # learn_add tool, the dashboard, the CLI). Absent leaves the row unstated,
    # which the context builder serves as a standing rule. Both write paths carry
    # it so the JSONL fallback tiers identically to the vector store.
    applies = cleaned.get("applies") or None
    # The Memory tab's edit names the row it rewrites: ``{"rule", "repo_scope"}``,
    # the same selector pair ``DELETE /api/lessons`` takes. Outside
    # LEARN_ADD_SCHEMA on purpose, so the learn_add tool cannot send it.
    replaces = _parse_lesson_replaces(body.get("replaces"))
    if isinstance(replaces, web.Response):
        return replaces
    if replaces is not None and canonical_scope(replaces[1]) != canonical_scope(repo_scope):
        return web.json_response(
            {"error": "an edit keeps its row's repo_scope", "code": "replaces_scope_mismatch"},
            status=400,
        )
    # Who this write is attributed to, derived by the server (never the body): a
    # person's own dashboard request, else whoever started the session's running
    # turn (``decisions.running_turn_initiator``). Stored on the row as ``written_by``
    # and named in the memory-change notice and audit record when it replaces lessons.
    from kiro_crew.shared_crew import memory_changes

    writer = memory_changes.writer_principal(request, state, sk)
    written_by = memory_changes.writer_stamp(writer)
    # The lesson origin gate reads the agent's own writes only (the MCP tool posts
    # with the internal secret): a person's dashboard Add or CLI call is the
    # person. The triggering turn is the latest turn opener in the caller's chat.
    # A channel session is left as it is, as in gate_consolidation_lessons: its
    # transport adds the person's row only after the reply, so the latest row
    # would misread the person's own learn_add as automatic.
    from kiro_crew.memory_origin_gate import configured_mode as _origin_mode
    from kiro_crew.memory_origin_gate import gate_learn_add, record_origin_gate
    from kiro_crew.messaging.link import is_channel_session_key

    lesson_source = "user_explicit"
    origin = None
    # The mode loads the config file, so it is read off the event loop.
    origin_mode = await asyncio.to_thread(_origin_mode)
    # A save from a session Slack shared members drive, in a turn one member's own
    # message opened (``dashboard/shared_turn.py`` set the writer, the only code that
    # does): a tip. It is stamped with that member and stored as a finding under its
    # own source, which ranks below ``user_explicit``: no dedup rule lets it retire
    # or rewrite a lesson a person typed. It carries no NOT-clause and no
    # ``preference`` category, and an edit is refused. Like any other finding, it
    # can still replace a similar finding the agent learned by itself.
    from kiro_crew.dashboard.shared_turn import MEMBER_WRITER
    from kiro_crew.slack.turn_requester import SHARED_TURN_REFUSAL, member_stamp

    member = request.get(MEMBER_WRITER)
    member = member if isinstance(member, tuple) else None
    if member is not None:
        from kiro_crew.memory_origin_gate import LESSON_SOURCE_MEMBER_TIP

        if replaces is not None:
            return web.json_response(
                {"error": SHARED_TURN_REFUSAL, "code": "member_tip_no_replace"}, status=403
            )
        member_key, member_person = member
        written_by = member_stamp(member_person, member_key)
        lesson_source, applies, negative = LESSON_SOURCE_MEMBER_TIP, LESSON_APPLIES_ON_TOPIC, None
        category = "knowledge" if category == "preference" else category
    elif (
        origin_mode != "off"
        and request.get("internal_auth") is True
        and not is_channel_session_key(sk)
    ):
        origin_slot = memory_changes.slot_for_session(state, sk)
        origin = gate_learn_add(
            applies,
            getattr(origin_slot, "messages", None),
            origin_mode,
            rule=rule,
            repo_scope=repo_scope,
        )
        applies, lesson_source = origin.applies, origin.source
        if origin.drop_negative:
            negative = None
    # Write to vector store if available, else JSONL
    # THE CALLER'S silo, not the global store. This is the agent's only durable
    # memory-write surface, so writing globally let a crew bound to one silo steer
    # every other crew's turns -- and, in the other direction, the crew's own
    # context injects only its silo's lessons, so its correction never reached its
    # own later turns. Falls back to the global store when the session names none,
    # which is where every install wrote before silos existed.
    _lesson_silo, refusal = await resolve_lesson_memory_store(request, state, "lessons.create")
    if refusal is not None:
        return refusal
    # A scope is judged only when a session loads its lessons, so one the saving
    # session's own project can never satisfy (often the repository's own folder name) is
    # stored, listed and never loaded. Asked here of the same gate and the same project
    # the next session start uses, so the answer reveals nothing that start would not.
    from kiro_crew.project_scope import project_scope_satisfied

    project = getattr(memory_changes.slot_for_session(state, sk), "project", None)
    scope_unmatched = False
    if repo_scope and project:
        scope_unmatched = not await asyncio.to_thread(project_scope_satisfied, repo_scope, project)
    from kiro_crew.memory_provider.chokepoints import session_route

    memory_route = await asyncio.to_thread(session_route, _lesson_silo, sk or None)
    if memory_route.replaces:
        if replaces is not None:
            return _lesson_replace_refusal("replace_vector_unsupported")
        if member is not None:
            # A provider's store keeps no source, so a tip would rank as the owner's.
            return web.json_response(
                {"error": SHARED_TURN_REFUSAL, "code": "member_tip_store_unsupported"}, status=403
            )
        from kiro_crew.memory_provider import lesson_routes

        return await lesson_routes.create(
            state,
            memory_route,
            store=_lesson_silo or "",
            session_key=sk,
            rule=rule,
            category=category,
            negative=negative,
            repo_scope=repo_scope,
            applies=applies,
            written_by=written_by,
            scope_unmatched=scope_unmatched,
        )
    memory_refusal = await _prepare_member_lesson_store(_lesson_silo)
    if memory_refusal is not None:
        return memory_refusal
    _lesson_mem = (
        await asyncio.to_thread(ContextBuilder.get_memory_for, memory_store=_lesson_silo)
        if _lesson_silo
        else _get_memory(state)
    )
    vs = _lesson_mem.vector_store
    if replaces is not None and vs is not None:
        # An edit goes to the tier the list read. The Memory tab offers Edit only on
        # JSONL rows (vector lessons are edited in the Semantic browser), and the
        # vector write would dedup, enrich or supersede rows the edit never named,
        # so an edit against a vector tier is refused. A V1 store holding no
        # decodable lesson is the list's JSONL fallback, so the edit goes there.
        if vs.algorithm_version == "v2" or await asyncio.to_thread(_vector_tier_populated, vs):
            return _lesson_replace_refusal("replace_vector_unsupported")
        vs = None
    if vs and member is not None:
        # The audit row names the member and the session, never the lesson's text.
        _sel().log_api_access(
            caller=member[0],
            operation="learn_add",
            outcome="allowed",
            source="slack_shared_access",
            resources=f"session={sk}",
        )
    # The review proposal a refused vector write filed instead; the file store files none.
    proposal_id: int | None = None
    proposal_restores = False
    # Rows the JSONL store's row cap dropped to make room; the vector store has none.
    evicted: Any = []
    if vs:
        # Embed the rule once off the event loop and reuse it for both the
        # contradiction scan and write_lesson's own dedup pass — the store
        # methods otherwise each perform a blocking in-process embed of the same
        # text. find_contradiction_candidates and write_lesson are synchronous
        # (blocking embed + O(N) cosine scan), so run them via to_thread to
        # avoid stalling concurrent dashboard/Slack requests.
        # Read the space generation BEFORE embedding: write_lesson cannot infer the
        # space of a vector computed out here, and a model swap landing between this
        # embed and the write would otherwise commit it into the wrong space.
        rule_emb_generation = vs.space_generation
        # Bounded: a saturated inference queue yields None here rather than holding
        # the request past the client timeout, and the lesson still lands below.
        rule_emb = await asyncio.to_thread(_embed_lesson_bounded, vs, rule)
        # The lesson tier policy's re-teach signal, before the write can merge into
        # the lesson it compares with: does this rule repeat one shadow would demote?
        # Only a person re-teaches: an agent's own write counts only when the chat's
        # latest input row is the person's (the origin gate's fail-closed rule).
        from kiro_crew import injection_receipts
        from kiro_crew import memory_shadow_trace as _trace
        from kiro_crew import memory_tier_policy as _tier_policy
        from kiro_crew.memory_origin_gate import TURN_HUMAN, triggering_turn

        # The shadow report's re-teach signal for every stage: the stored lessons
        # this rule comes within the re-teach bar of, read before the write too.
        # Both flags load the config file, so they are read off the event loop:
        # on the loop they held every other request while each save read them.
        tier_mode, teach = await asyncio.to_thread(
            lambda: (_tier_policy.configured_mode(), rule_emb is not None and _trace.observing())
        )
        by_person = (
            member is None  # a member's tip re-teaches nothing
            and (tier_mode == _tier_policy.MODE_SHADOW or teach)
            and rule_emb is not None
            and (
                request.get("internal_auth") is not True
                or triggering_turn(
                    getattr(memory_changes.slot_for_session(state, sk), "messages", None)
                )
                == TURN_HUMAN
            )
        )
        if by_person and tier_mode == _tier_policy.MODE_SHADOW:
            await asyncio.to_thread(
                _tier_policy.record_reteach, vs, rule_emb, tier_mode, session_key=sk
            )
        if by_person and teach:
            neighbours = await asyncio.to_thread(_trace.reteach_neighbours, vs, rule_emb)
            injection_receipts.schedule_write(
                injection_receipts.build_outcome_line(
                    injection_receipts.LEARN_ADD,
                    session_key=sk,
                    store=_lesson_silo or "",
                    ids=neighbours,
                )
            )
        # Persist the lesson immediately so the request returns fast. The
        # contradiction sweep below makes a per-candidate LLM call (~27s each);
        # running it inline would exceed the MCP client's 30s timeout while the
        # write still completed server-side, so the caller would see a "timeout"
        # for a lesson that was actually saved (and re-saved on every retry).
        # Writing first, then sweeping in the background, keeps the slow LLM call
        # off the request path.
        result = await asyncio.to_thread(
            vs.write_lesson,
            rule,
            category,
            negative,
            lesson_source,
            rule_emb,
            rule_emb_generation,
            repo_scope,
            applies=applies,
            # The embed above was attempted; a None from it must not trigger a
            # second, unbounded embed of the same text inside the write.
            rule_emb_resolved=True,
            # The write embeds no stored lesson: one that still lacks a vector is the
            # standing repair sweep's to fill. Until it does, both semantic checks
            # (dedup here, the contradiction scan below) pass it over; the exact-rule,
            # substring and keyword-overlap rules still apply to it.
            written_by=written_by,
        )
        # Sweep ONLY when the lesson actually landed. The write declines for a value
        # its preflight refuses (reachable because ``negative`` is forwarded here) and
        # for a dedup refusal. Discarding the result would let a refused write still
        # run the sweep below, where _resolve_and_supersede would delete_semantic an
        # older contradicted lesson whose "replacement" was never stored -- destroying
        # a lesson on a request that persisted nothing, under HTTP 200. Superseding on
        # the authority of a write that did not happen is wrong for every declining
        # outcome, so gate on ``wrote`` rather than on the cause.
        outcome = result.outcome.value
        reason = result.reason
        stored = result.stored
        # The row this write landed on, so the chat's saved-lesson row can open it.
        saved_key = result.key
        # The row that already held it, on an exact repeat only.
        matched_key = result.match_key
        proposal_id, proposal_restores = result.proposal_id, result.proposal_restores
        if origin is not None and origin.gate.loggable:
            await asyncio.to_thread(record_origin_gate, vs, origin.gate)
        # Redacted through the SAME chain this handler already applies to a lesson's
        # rule and category below (`_redact_memory_field`, which walks a list). A
        # superseded rule is stored user text leaving the process, so a credential or
        # an exfiltration URL that a user once put in a lesson must not be handed back
        # in a response -- and this path is worse than a read, because the row is being
        # deleted, so this response is the one place that text is echoed at all.
        # Redacting HERE covers both readers: the dashboard and the ``learn_add`` tool
        # each see only what this route sends.
        superseded = _redact_memory_field(list(result.superseded))
        # The stored lesson a ``deduped`` write lost to, redacted on the same chain
        # for the same reason: it is stored user text leaving the process. Naming it
        # lets a caller act on the winner directly instead of paging the list route.
        winner = _redact_memory_field(result.winner) if result.winner else None
        # The scope goes out as the ``DELETE /api/lessons`` selector that names the
        # winner's row: ``""`` for a global row, the fragment for a scoped one, and
        # ``None`` when the fragment is unusable or carries a credential shape, so a
        # stored scope never leaves this route unredacted.
        winner_repo_scope = (
            _lesson_scope_selector(result.winner_repo_scope) if result.winner else None
        )
        # Avoid even scanning or scheduling the model-based sweep for V2;
        # explicit corrections remain available through the owner review flow.
        # Skipped without a rule vector too: the scan would embed the rule again
        # on the embedder's default wait, behind the same full queue, and hold
        # this request past the client timeout. That lesson gets no sweep.
        # A member's tip runs no sweep: a model verdict on it retires nobody's lesson.
        if (
            result.wrote
            and member is None
            and rule_emb is not None
            and getattr(vs, "algorithm_version", "v1") != "v2"
        ):
            candidates = await asyncio.to_thread(
                vs.find_contradiction_candidates, rule, 0.4, 0.85, rule_emb, repo_scope
            )
            # A second deletion route, and it ends in delete_semantic on an LLM
            # verdict. The invariant is on the CANDIDATE, not on the submission:
            # a model-guessed contradiction may retire only a finding (on_topic). A
            # standing (always) candidate is always protected, and an unstated
            # candidate is protected too -- injection serves it AS a standing rule,
            # and on a store predating the field every row is unstated.
            #
            # So the filter is unconditional and reads the CANDIDATE's persisted tier
            # via _candidate_applies, which fails safe to unstated (protected). The
            # submission's tier is deliberately not consulted: a model verdict is not
            # authority to delete a standing rule the user filed, whichever tier the
            # submission carries. Gating on the submission (its old form,
            # `if result.applies == on_topic`) fired only for a finding submission,
            # so a standing or unstated submission skipped the guard and the sweep
            # could tombstone a standing candidate the model called contradictory --
            # with no recovery, since the "self-heals on the next learn_add" note
            # below covers a MISSED sweep, not a wrong deletion. This is stricter
            # than write_lesson's deterministic dedup scan, which may let a standing
            # submission retire a finding, because that scan decides on text while
            # this one decides on a guess.
            #
            # A finding a person saved on purpose (``user_explicit``, or a row whose
            # writer is unknown) is protected too: the V2 store already gives such
            # rows owner review rather than a model's delete, and a deletion here
            # runs after learn_add returned, so its caller never hears of it.
            candidates = [
                candidate
                for candidate in candidates
                if _candidate_applies(candidate) == LESSON_APPLIES_ON_TOPIC
                and _candidate_sweepable_source(candidate)
            ]
            if candidates:
                # Fire-and-forget via this module's _background_tasks
                # pattern. The sweep only supersedes OTHER (older) lessons, never
                # the one just written (self-match scores ~1.0, above the 0.85
                # candidate ceiling), so deferring it is safe. No retry/queue: a
                # missed sweep self-heals on the next learn_add touching the topic.
                # The removal row goes only to the agent's own chat on the default
                # store: a browser or app call may carry another chat's key, and
                # post_notice keeps a named store's lessons out of the transcript too.
                task = asyncio.create_task(
                    _resolve_and_supersede(
                        state,
                        sk,
                        rule,
                        candidates,
                        vs,
                        announce=not _lesson_silo,
                        show_in_chat=request.get("internal_auth") is True and not _lesson_silo,
                    )
                )
                state._background_tasks.add(task)
                task.add_done_callback(state._background_tasks.discard)
    elif member is not None:
        # The file store keeps no source, and at its row cap a save evicts the oldest
        # finding, whoever wrote it: a tip there could cost the owner a lesson.
        return web.json_response(
            {"error": SHARED_TURN_REFUSAL, "code": "member_tip_store_unsupported"}, status=403
        )
    else:
        named = cleaned.get("workspace")
        if not _lesson_silo and scope == "workspace":
            own = _get_active_workspace(state, sk)
            # A workspace-scoped write that names no workspace takes the requesting
            # session's. When that resolves to "default" -- no key, or a key with no
            # live slot -- the write would land in the GLOBAL file, which every
            # workspace reads. Refuse it, like the delete route refuses
            # scope='workspace' without a name, rather than widen its reach.
            if not named and own == "default":
                return web.json_response(
                    {
                        "error": "scope='workspace' requires a workspace name: this "
                        "session has no workspace of its own; use scope='global' or "
                        "name the workspace",
                        "code": "workspace_required",
                    },
                    status=400,
                )
            # A named workspace is honoured only when it is the caller's own or the
            # caller is the operator's browser: any other session would write
            # another workspace's file.
            if named and named != own and not _is_operator_browser(request, sk):
                error = f"workspace '{named}' is not this session's workspace"
                _sel().log_api_access(
                    caller=sk,
                    operation="learn_add",
                    outcome="denied",
                    source="dashboard",
                    resources="workspace_not_owned",
                    error=error,
                )
                return web.json_response(
                    {"error": error, "code": "workspace_not_owned"}, status=403
                )
        lesson = Lesson(
            rule=rule,
            category=category,
            negative=negative,
            repo_scope=repo_scope,
            applies=applies,
            ts=datetime.now(timezone.utc).isoformat(),
            written_by=written_by,
        )
        # An edit names a file it rewrites, so a workspace it names must be a
        # configured one, as DELETE requires: an unmapped name resolves to the
        # default workspace's file, and "default" is the global file's name.
        if replaces is not None and scope == "workspace" and named:
            cfg = await asyncio.to_thread(KiroCrewConfig.load)
            if named == "default" or named not in cfg.workspaces:
                return web.json_response(
                    {
                        "error": f"workspace '{named}' is not configured",
                        "code": "workspace_unknown",
                    },
                    status=400,
                )
        store = _lesson_jsonl_store(state, _lesson_silo, scope, named, session_key=sk)
        # save_or_enrich, not save: a re-submit of a stored rule carrying a new
        # NOT-clause has to attach it rather than be skipped as a duplicate.
        # Off the loop because it reads the file and rewrites it whole -- the
        # same reason dashboard/ws.py offloads load_all.
        #
        # Every arm of _lesson_jsonl_store shares the vector store's volatile-text
        # predicate and otherwise answers with its original three outcomes, plus
        # ``deduped`` for a kept NOT-clause.
        # ``refused`` means neither field was persisted; this is the one content
        # refusal the fallback owns, and its string outcome matches
        # LessonWriteOutcome on the wire.
        replaced_rules: list[str] = []
        kept_rows: list[Lesson] = []
        evicted_rules: list[str] = []
        if replaces is not None:
            # An edit rewrites its row in place, under the store lock, so the row
            # count never moves and the cap never evicts an unrelated lesson.
            outcome = await asyncio.to_thread(store.replace_rule, replaces[0], replaces[1], lesson)
            if outcome in ("missing", "ambiguous", "collision"):
                return _lesson_replace_refusal(
                    f"replace_{'source_missing' if outcome == 'missing' else outcome}"
                )
            # The screens judged the new rule with the row's STORED clause, which the
            # body never carries, so the reason comes from the store, never capacity.
            if outcome == "refused_volatile":
                return _lesson_replace_refusal("volatile_session_fact")
            if outcome == "refused_injection":
                return _lesson_replace_refusal(SemanticRejectCode.INJECTION.value)
            # The old wording is what the edit replaced: naming it sends the edit
            # through the same redacted audit and collaborator notice as any write
            # that replaces a lesson.
            replaced_rules.append(replaces[0])
        else:
            outcome = await asyncio.to_thread(
                functools.partial(
                    store.save_or_enrich,
                    lesson,
                    superseded_out=replaced_rules,
                    kept_out=kept_rows,
                    evicted_out=evicted_rules,
                )
            )
        # This store has exactly THREE refusal paths this route can reach -- the
        # volatile-text predicate, the blocked-content screen and the row cap
        # (its length cap cannot fire: LEARN_ADD_SCHEMA refused an over-cap field
        # first) -- and all answer with the bare ``refused`` string, so the
        # cause has to be re-derived here.
        # Re-running the predicates is exact rather than a guess: they are the same
        # pure-text calls the store made, and the listing's ``_safe_lesson`` re-derives
        # the first the same way for its own surface. Reporting every refusal as
        # ``volatile_session_fact`` told a user at the row cap to reword a rule
        # whose wording was never the problem. The blocked-content reason is the
        # vector store's own code, so both stores answer one text alike.
        reason = None
        if outcome == "refused":
            if contains_volatile_lesson_fact(rule, negative):
                reason = "volatile_session_fact"
            elif lesson_contains_injection(rule, negative):
                reason = SemanticRejectCode.INJECTION.value
            else:
                reason = LESSON_REFUSED_AT_CAPACITY
        stored = outcome not in ("refused", "deduped")
        # Only a ``preference`` insert supersedes here: it replaces the stored
        # preferences it conflicts with (newest wins). Every other rule matches on
        # exact rule text plus scope and either attaches a clause or reports
        # ``unchanged``, so this store keeps both a general rule and the narrower
        # rule containing it, which the vector store does not. (It can still drop
        # the oldest record to the ``_MAX_LESSONS_TOTAL`` cap, but that is an
        # eviction, not this write superseding a rule it overlaps, so it is sent as
        # ``evicted``.) Redacted on the same chain as the vector path.
        superseded = _redact_memory_field(replaced_rules) if replaced_rules else []
        evicted = _redact_memory_field(evicted_rules) if evicted_rules else []
        # This store's one ``deduped``: a stored preference kept its NOT-clause over a
        # re-add with none, and is named like the vector path's winner.
        winner = winner_repo_scope = None
        if kept_rows:
            from kiro_crew.vector_memory_runtime.lessons import _lesson_display_text

            reason = "stored_clause_kept"
            winner = _redact_memory_field(_lesson_display_text(vars(kept_rows[0])))
            winner_repo_scope = _lesson_scope_selector(kept_rows[0].repo_scope)
        # JSONL rows have no semantic key to open.
        saved_key = None
        matched_key = None
    # Refreshed unconditionally, and deliberately so. Gating the push on the
    # write having landed would be wrong: a DECLINING
    # outcome can still have mutated the store. ``write_lesson``'s second pass
    # DELETES a row it supersedes and keeps scanning, so with a containment chain
    # (A inside R inside B) whose rows are visited A-first -- and the scan order is
    # effectively random, since get_lessons orders by updated_at DESC, then by md5
    # key within one stamp -- A is removed and the call then returns ``deduped`` for
    # B. The store changed while ``wrote`` is False, so gating on it would leave
    # connected dashboards showing a lesson that is gone.
    # Reporting mutation separately would buy nothing over refreshing always: an extra
    # refresh on a no-op re-submit costs a redundant list fetch, a missed one shows
    # deleted data.
    state.push_refresh("lessons")
    # The app-facing signal is narrower than the refresh above: it fires only when
    # the store changed, and only for the global store an app token's read
    # resolves to, so a write into a crew's or crewmate's silo stays silent.
    if not _lesson_silo:
        change = lesson_write_action(str(outcome), bool(superseded))
        if change is not None:
            emit_lessons_changed(change, LESSON_SOURCE_USER)
    # Newest wins, and everyone is told: a write that replaced stored lessons is
    # audited with who changed what, and in a shared Crew the session gets a
    # notice and every collaborator a frame. Never fails the write.
    if superseded:
        try:
            memory_changes.announce_replacement(
                state,
                writer,
                session_key=sk,
                category=category,
                new_rule=str(_redact_memory_field(rule) or ""),
                replaced=[str(s) for s in superseded],
                memory_store=_lesson_silo,
            )
        except Exception:
            logger.debug("memory change announcement failed", exc_info=True)
    # One chat row per write that changed the store; the recorder drops every
    # other outcome, and a caller with no chat of its own draws nothing.
    # ``pin_follows`` is sent by ``pinned_memory``'s remember_and_pin, whose pin then
    # draws the one row for the action. Only a new lesson with a key leaves its row to
    # the pin: with no key nothing is pinned, and a lesson merged into a stored one may
    # already be pinned, so those keep their own row. Outside LEARN_ADD_SCHEMA, so
    # learn_add cannot send it, and it only ever removes a display row.
    pin_draws_row = (
        body.get("pin_follows") is True and bool(saved_key) and str(outcome) == "inserted"
    )
    # A lesson a person taught is pinned to their chat; that pin draws the one row.
    from kiro_crew.dashboard.handlers.cron_lesson_autopin import maybe_pin

    # An exact repeat is not ``stored`` as submitted, but the row that already holds
    # it says what the person taught, so it is the one pinned.
    auto_pin = await maybe_pin(
        request,
        state,
        sk,
        body,
        stored=stored or bool(matched_key),
        key=saved_key or matched_key,
        vectors=vs if saved_key or matched_key else None,
    )
    if not pin_draws_row and auto_pin != "pinned":
        await _surface_lesson_saved(
            request, state, sk, rule, outcome, saved_key, store=_lesson_silo
        )
    # ``ok`` answers the question the caller actually asked -- is the lesson I
    # submitted in the store -- so it stays true for a no-op re-submit (it is stored,
    # there was simply nothing to write) and turns false when a dedup rule or
    # validation kept it out. An unconditional true would tell the caller its
    # lesson was saved even when the store refused the value, and the ``learn_add``
    # tool and the CLI would both report "Saved" on that response.
    # ``outcome`` and ``reason`` are additive, so a client that only reads ``ok``
    # keeps working. ``superseded`` is additive for the same reason, and it is the
    # only channel that can carry the rules this write DELETED: they are tombstoned,
    # so a client that re-reads /api/lessons after this response cannot see what it
    # lost. Always present, empty when nothing was superseded, so a client does not
    # have to tell "no deletions" from "this gateway is too old to say".
    response: dict[str, Any] = {
        "ok": stored,
        "outcome": outcome,
        "reason": reason,
        "superseded": superseded,
    }
    # Sent only when the row cap dropped an older lesson to make room: that row is
    # gone from the file, so this response is the one place it is named.
    if evicted:
        response["evicted"] = evicted
    # The row the lesson landed on, or the one holding an exact repeat, for pinned memory.
    if stored and (saved_key or matched_key):
        response["key"] = saved_key or matched_key
    # What the auto-pin of a lesson a person taught did; absent when none was asked.
    if auto_pin:
        response["pin"] = auto_pin
    # ``winner`` is additive too, and sent only on the outcome that has one: the
    # stored lesson a ``deduped`` write lost to, with that row's own scope.
    if winner:
        response["winner"] = winner
        response["winner_repo_scope"] = winner_repo_scope
    # A refusal the store kept as a review proposal names it, and whether it would
    # bring back a removed lesson, which only the owner can do.
    if proposal_id is not None:
        response["proposal_id"] = proposal_id
        response["proposal_restores"] = proposal_restores
    # In the vector store a re-add of a superseded rule from a caller that is not the
    # owner is refused the same way, so the notice must not offer it as the restore
    # path. The file store keeps no tombstone, so a re-add there just saves.
    if superseded and vs and lesson_source != "user_explicit":
        response["restore_needs_owner"] = True
    if stored and scope_unmatched:
        response["scope_unmatched"] = True
    # ``swept`` names what an EARLIER save's background sweep deleted after that save
    # had answered: no other response can carry it. Stored text, redacted like
    # ``superseded``.
    from kiro_crew.dashboard.handlers.cron_lesson_supersede import _take_contradiction_notices

    swept = _take_contradiction_notices(request, sk)
    if swept:
        response.update(_redact_memory_field(swept))
    return web.json_response(response)


async def api_lessons_delete(request: web.Request) -> web.Response:
    """DELETE /api/lessons — remove lessons by substring."""
    denied = await require_owner_for_dashboard_caller(request, "lessons.delete")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    # Require the SAME session recognition as ``api_lessons_create``, via the
    # shared ``_recognize_session`` gate. Before this gate, deleting a lesson
    # was LESS protected than adding one: a key that create rejects with HTTP
    # 400 "unknown session" (forged, or a fresh background session whose
    # transcript hasn't flushed yet) could still substring-delete any durable
    # lesson. That asymmetry also breaks the remove-then-re-add consolidation
    # pattern non-atomically — the destructive remove succeeds, then the
    # re-add is refused, and the lesson is lost. Gating delete the same way
    # makes the pattern fail closed at step one.
    #
    # Every restricted mode forbids induced persistent writes.
    sk = request.headers.get("X-Session-Key", "")
    refusal = await _recognize_session(
        state,
        sk,
        "lessons.delete",
        blocks_persisted_mode=is_incognito_transcript,
        memory_route=True,
        memory_write=True,
    )
    if refusal is not None:
        return refusal
    if _is_restricted_session(state, request):
        _sel().log_api_access(
            caller=sk,
            operation="lessons.delete",
            outcome="denied",
            source="dashboard",
            resources=sk,
        )
        return web.json_response(
            {"error": "Memory writes are not allowed in this session mode."}, status=403
        )
    # Default cap: the body is a rule substring plus scope/workspace selectors.
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    from ._shared import string_field_error

    rule_sub = body.get("rule", "")
    if (not_string := string_field_error("rule", rule_sub)) is not None:
        return not_string
    rule_sub = rule_sub.strip()
    if not rule_sub:
        return web.json_response({"error": "rule substring required"}, status=400)
    scope = body.get("scope", "global")
    # The JSONL tier selector pair. ``scope`` picks the file and ``workspace``
    # names it, so the two are validated together: a workspace-tier delete with
    # no name would fall through to the ACTIVE workspace's file (or the global
    # one) and remove a matching row the caller never pointed at, and a name
    # without the tier would be silently ignored. Both are refused with 400.
    # ``isinstance`` first: a non-string (a list, a dict) is unhashable, and the
    # membership test alone would turn a malformed body into a 500.
    if not isinstance(scope, str) or scope not in ALLOWED_LESSON_SCOPES:
        return web.json_response(
            {"error": "scope must be 'global' or 'workspace'", "code": "scope_not_allowed"},
            status=400,
        )
    workspace = body.get("workspace")
    if workspace is not None and (
        not isinstance(workspace, str) or not WORKSPACE_NAME_RE.match(workspace)
    ):
        return web.json_response(
            {"error": "workspace is not a valid workspace name", "code": "workspace_invalid"},
            status=400,
        )
    if scope == "workspace" and not workspace:
        return web.json_response(
            {
                "error": "scope='workspace' requires a workspace name",
                "code": "workspace_required",
            },
            status=400,
        )
    # "default" is the reserved name of the GLOBAL file: ``_get_lessons`` maps it
    # to ``state.lessons``, so accepting it under scope='workspace' would route a
    # workspace-tier delete onto the global rows.
    if scope == "workspace" and workspace == "default":
        return web.json_response(
            {
                "error": "'default' is the global lessons file; use scope='global'",
                "code": "workspace_reserved",
            },
            status=400,
        )
    # A name the configured workspace map does not hold is refused too:
    # ``workspace_dir_for`` resolves an unmapped name to the DEFAULT workspace
    # directory (logged, never raised), so a typo would land the delete on the
    # default workspace's lessons file rather than on an empty one of its own.
    if scope == "workspace":
        cfg = await asyncio.to_thread(KiroCrewConfig.load)
        if workspace not in cfg.workspaces:
            return web.json_response(
                {
                    "error": f"workspace '{workspace}' is not configured",
                    "code": "workspace_unknown",
                },
                status=400,
            )
    if workspace and scope != "workspace":
        return web.json_response(
            {
                "error": "workspace is only meaningful with scope='workspace'",
                "code": "workspace_without_scope",
            },
            status=400,
        )
    # Optional repo_scope discriminator. A lesson's identity is the pair
    # ``(rule, repo_scope)``: a scoped row and a same-rule global row are two
    # distinct lessons, and this selector decides which of them the delete
    # reaches. This is a DIFFERENT axis from the legacy ``scope`` selector
    # above (global/workspace tier), so it is a distinct body field.
    #
    # Absent key -> not selective: scope stays out of the match and every
    # substring hit is removed, so an existing client is unaffected and no
    # stored row migrates. Present key -> selective, including an empty or
    # whitespace-only string, which targets the unscoped (global) rows.
    # ``sentinel`` distinguishes the two: ``body.get(..., sentinel)`` cannot
    # collapse a present empty string into "absent" the way ``or None`` would.
    #
    # A present value is refused unless it is a string: coercing a JSON null
    # to "" would silently turn "no selector" into "delete the global rows".
    # A nonempty selector the write surface would refuse (a bare "/", an
    # absolute path, a dot segment) is refused for the mirror reason -- no
    # admissibly stored row carries it, so canonical folding would land the
    # delete on rows the caller never named.
    _no_scope_key = object()
    _rs = body.get("repo_scope", _no_scope_key)
    if _rs is _no_scope_key:
        repo_scope = None
    elif not isinstance(_rs, str):
        return web.json_response(
            {"error": "repo_scope must be a string", "code": "repo_scope_not_string"},
            status=400,
        )
    elif scope_selector_is_inadmissible(_rs):
        return web.json_response(
            {
                "error": "repo_scope does not name a usable scope",
                "code": "repo_scope_inadmissible",
            },
            status=400,
        )
    else:
        repo_scope = _rs
    # Optional exact-match mode. The rule selector is a SUBSTRING by default --
    # the CLI and MCP callers target a lesson by a fragment -- so a caller that
    # holds the whole rule and means exactly that row (a table row's Delete
    # button) says so, or "use tabs" would also take "always use tabs". Only a
    # JSON boolean is accepted: a truthy string such as "false" must not turn
    # exact on, and a falsy one must not silently widen the delete.
    exact = body.get("exact", False)
    if not isinstance(exact, bool):
        return web.json_response(
            {"error": "exact must be a boolean", "code": "exact_not_bool"}, status=400
        )
    # Optional keep-one mode: delete only the extra copies of identical lessons
    # among the matches, keeping the oldest of each, so duplicates can be
    # collapsed without deleting the lesson and re-adding it. JSON boolean only,
    # for the same reason as ``exact``.
    keep_one = body.get("keep_one", False)
    if not isinstance(keep_one, bool):
        return web.json_response(
            {"error": "keep_one must be a boolean", "code": "keep_one_not_bool"}, status=400
        )
    # Delete from the vector store if active; fall through to JSONL (V1) below.
    # THE CALLER'S silo, not the global store. This is the agent's only durable
    # memory-write surface, so writing globally let a crew bound to one silo steer
    # every other crew's turns -- and, in the other direction, the crew's own
    # context injects only its silo's lessons, so its correction never reached its
    # own later turns. Falls back to the global store when the session names none,
    # which is where every install wrote before silos existed.
    _lesson_silo, refusal = await resolve_lesson_memory_store(request, state, "lessons.delete")
    if refusal is not None:
        return refusal
    from kiro_crew.memory_provider.chokepoints import session_route

    # Only a workspace's lessons file holds workspace-tier rows: the vector store and a
    # memory provider carry no tier, so a workspace-tier delete goes to that file alone
    # and never reaches them (it would remove a global lesson the caller did not name).
    # A silo has no workspace files (_lesson_jsonl_store ignores the tier for it, as the
    # create route does), so its deletes keep their one store.
    workspace_tier = scope == "workspace" and not _lesson_silo
    memory_route = await asyncio.to_thread(session_route, _lesson_silo, sk or None)
    if memory_route.replaces and workspace_tier:
        # The provider is the live lesson store and holds no workspace tier; the
        # built-in workspace file is inactive while it replaces it, so nothing is
        # removed from either.
        return web.json_response({"ok": False})
    if memory_route.replaces:
        from kiro_crew.memory_provider import lesson_routes

        return await lesson_routes.delete(
            state,
            memory_route,
            store=_lesson_silo or "",
            session_key=sk,
            rule=rule_sub,
            repo_scope=repo_scope,
            scoped=_rs is not _no_scope_key,
            exact=exact,
            keep_one=keep_one,
        )
    memory_refusal = await _prepare_member_lesson_store(_lesson_silo)
    if memory_refusal is not None:
        return memory_refusal
    _lesson_mem = (
        await asyncio.to_thread(ContextBuilder.get_memory_for, memory_store=_lesson_silo)
        if _lesson_silo
        else _get_memory(state)
    )
    vs = _lesson_mem.vector_store
    vs_lessons = await asyncio.to_thread(vs.get_lessons) if vs else None
    # `vs and` rather than `vs_lessons` alone: the rows do not narrow the store,
    # and the store is a real union now that it is resolved per caller instead of
    # arriving untyped from the global getter.
    ok = False
    vector_tier_live = bool(vs and (vs_lessons or vs.algorithm_version == "v2"))
    v2 = vs is not None and vs.algorithm_version == "v2"
    if workspace_tier and v2 and not _is_operator_browser(request, sk):
        # On a V2 store a workspace file is reached only through this selector, so
        # it is held to the caller's own workspace, as the create route holds a
        # workspace write.
        # shortcut: V1 and JSONL-only installs still let a session name any
        # configured workspace here; the same check there would refuse deletes those
        # installs accept.
        if workspace != _get_active_workspace(state, sk):
            error = f"workspace '{workspace}' is not this session's workspace"
            _sel().log_api_access(
                caller=sk,
                operation="learn_remove",
                outcome="denied",
                source="dashboard",
                resources="workspace_not_owned",
                error=error,
            )
            return web.json_response({"error": error, "code": "workspace_not_owned"}, status=403)
    if vs and not workspace_tier and vector_tier_live:
        ok = await asyncio.to_thread(
            vs.delete_lesson, rule_sub, repo_scope, exact=exact, keep_one=keep_one
        )
    # A workspace-tier delete always goes to the named workspace's file. Otherwise,
    # V1 only: when the vector store matched nothing, try the JSONL tier, as
    # ``kirocrew learn remove`` does. Injection falls back to that file when every
    # vector row is withheld, so a lesson active in every turn must stay
    # removable. A V2 member's database is its only lesson store, so it stops here.
    if not ok and (workspace_tier or not (vs is not None and vs.algorithm_version == "v2")):

        # Off the loop, store lookup included. remove() takes the store's shared
        # lock, which a worker thread can be holding across file I/O for a
        # concurrent save_or_enrich, and resolving a workspace's store can wait on
        # the context builder's store lock -- so either inline would stall every
        # task on the event loop. Same reason api_lessons_create offloads its write.
        def _remove_from_file() -> bool:
            store = _lesson_jsonl_store(state, _lesson_silo, scope, workspace)
            return store.remove(rule_sub, repo_scope, exact=exact, keep_one=keep_one)

        ok = await asyncio.to_thread(_remove_from_file)
    if ok:
        state.push_refresh("lessons")
        # Global store only, for the reason the create route gives.
        if not _lesson_silo:
            emit_lessons_changed(LESSON_REMOVED, LESSON_SOURCE_USER)
    return web.json_response({"ok": ok})


async def api_lessons_update(request: web.Request) -> web.Response:
    """PATCH /api/lessons — change one lesson's ``applies`` tier in place.

    Gated like the create route, since a re-tier changes what later sessions are
    given. Only a vector store holding the lessons can do it; where they live in the
    JSONL fallback the route answers ``unsupported`` and a re-tier stays a delete
    plus an add.
    """
    denied = await require_owner_for_dashboard_caller(request, "lessons.update")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    sk = request.headers.get("X-Session-Key", "")
    refusal = await _recognize_session(
        state,
        sk,
        "lessons.update",
        blocks_persisted_mode=is_incognito_transcript,
        memory_route=True,
        memory_write=True,
    )
    if refusal is not None:
        return refusal
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    writes_off = memory_writes_off_key(cfg.memory)
    if _is_restricted_session(state, request):
        code = "restricted_session"
    elif writes_off == "memory.persistence_enabled":
        code = "persistence_disabled"
    elif writes_off is not None:
        code = "writes_disabled"
    else:
        code = ""
    if code:
        _sel().log_api_access(
            caller=sk,
            operation="lessons.update",
            outcome="denied",
            source="dashboard",
            resources=code,
        )
        reason = (
            "Memory writes are not allowed in this session mode."
            if code == "restricted_session"
            else f"Persistent memory writes are disabled ({writes_off} is false)."
        )
        return web.json_response({"error": reason, "code": code}, status=403)
    refusal = await _agent_memory_writes_refusal(state, sk, "learn_update")
    if refusal is not None:
        return refusal
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    known = {f.name for f in LEARN_UPDATE_SCHEMA.fields}
    try:
        cleaned = validate_tool_args(
            {k: v for k, v in body.items() if k in known}, LEARN_UPDATE_SCHEMA
        )
    except ValidationError as exc:
        return web.json_response({"error": str(exc), "code": "validation_error"}, status=400)
    # The lesson origin gate covers a re-tier too: under ``enforce`` the agent
    # cannot move a lesson into the standing tier from a turn no person sent, or
    # a demoted learn_add would be one learn_update away from ``always``. Same
    # caller and channel rules as the create route.
    from kiro_crew.memory_origin_gate import MODE_ENFORCE
    from kiro_crew.memory_origin_gate import configured_mode as _origin_mode
    from kiro_crew.memory_origin_gate import gate_learn_add
    from kiro_crew.messaging.link import is_channel_session_key
    from kiro_crew.shared_crew import memory_changes

    if (
        request.get("internal_auth") is True
        and not is_channel_session_key(sk)
        and _origin_mode() == MODE_ENFORCE
    ):
        origin_slot = memory_changes.slot_for_session(state, sk)
        origin = gate_learn_add(
            cleaned["applies"],
            getattr(origin_slot, "messages", None),
            MODE_ENFORCE,
            rule=cleaned["rule"],
            repo_scope=cleaned.get("repo_scope"),
        )
        if origin.gate.demoted:
            _sel().log_api_access(
                caller=sk,
                operation="lessons.update",
                outcome="denied",
                source="dashboard",
                resources="origin_gate",
            )
            return web.json_response(
                {
                    "error": "A lesson moves into the standing tier only from a person's turn.",
                    "code": "origin_gate",
                },
                status=403,
            )
    _lesson_silo, refusal = await resolve_lesson_memory_store(request, state, "lessons.update")
    if refusal is not None:
        return refusal
    from kiro_crew.memory_provider.chokepoints import session_route

    memory_route = await asyncio.to_thread(session_route, _lesson_silo, sk or None)
    if memory_route.replaces:
        from kiro_crew.memory_provider import lesson_routes

        return await lesson_routes.update(
            state,
            memory_route,
            store=_lesson_silo or "",
            session_key=sk,
            rule=cleaned["rule"],
            repo_scope=cleaned.get("repo_scope"),
            current=cleaned["current"],
            applies=cleaned["applies"],
        )
    memory_refusal = await _prepare_member_lesson_store(_lesson_silo)
    if memory_refusal is not None:
        return memory_refusal
    _lesson_mem = (
        await asyncio.to_thread(ContextBuilder.get_memory_for, memory_store=_lesson_silo)
        if _lesson_silo
        else _get_memory(state)
    )
    vs = _lesson_mem.vector_store
    # A V1 vector store with no decodable lesson leaves the lessons in the JSONL
    # file, which is what the list then shows.
    if vs is None or (
        vs.algorithm_version != "v2" and not await asyncio.to_thread(vs.has_any_decodable_lesson)
    ):
        return web.json_response({"ok": False, "outcome": "unsupported"})
    outcome = await asyncio.to_thread(
        vs.update_lesson_applies,
        cleaned["rule"],
        cleaned.get("repo_scope"),
        current=cleaned["current"],
        applies=cleaned["applies"],
    )
    if outcome == "updated":
        state.push_refresh("lessons")
        if not _lesson_silo:
            emit_lessons_changed(LESSON_UPDATED, LESSON_SOURCE_USER)
    return web.json_response({"ok": outcome in ("updated", "unchanged"), "outcome": outcome})


async def api_lessons_trigger(request: web.Request) -> web.Response:
    """PUT /api/lessons/trigger — set or clear one lesson's trigger in place.

    Body: ``{"rule", "repo_scope"?, "trigger": {...} | null}``. Gated like PATCH.
    A trigger only shows its lesson at a matching call; it never refuses one.
    """
    from kiro_crew.lesson_triggers import TriggerError, parse_trigger

    denied = await require_owner_for_dashboard_caller(request, "lessons.trigger")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    sk = request.headers.get("X-Session-Key", "")
    refusal = await _recognize_session(
        state,
        sk,
        "lessons.trigger",
        blocks_persisted_mode=is_incognito_transcript,
        memory_write=True,
    )
    if refusal is not None:
        return refusal
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    writes_off = memory_writes_off_key(cfg.memory)
    if _is_restricted_session(state, request) or writes_off is not None:
        code = "restricted_session" if writes_off is None else "writes_disabled"
        _sel().log_api_access(
            caller=sk,
            operation="lessons.trigger",
            outcome="denied",
            source="dashboard",
            resources=code,
        )
        return web.json_response(
            {"error": "Memory writes are not allowed.", "code": code}, status=403
        )
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    rule = body.get("rule")
    if not isinstance(rule, str) or not rule.strip():
        return web.json_response(
            {"error": "rule is required", "code": "validation_error"}, status=400
        )
    repo_scope = body.get("repo_scope")
    if repo_scope is not None and not isinstance(repo_scope, str):
        return web.json_response(
            {"error": "repo_scope must be a string", "code": "validation_error"}, status=400
        )
    raw_trigger = body.get("trigger")
    trigger_value: dict[str, str] | None = None
    if raw_trigger is not None:
        try:
            parsed = parse_trigger(raw_trigger)
        except TriggerError as exc:
            return web.json_response({"error": str(exc), "code": "validation_error"}, status=400)
        trigger_value = parsed.to_value()
    _lesson_silo, refusal = await resolve_lesson_memory_store(request, state, "lessons.trigger")
    if refusal is not None:
        return refusal
    from kiro_crew.memory_provider.chokepoints import session_route

    memory_route = await asyncio.to_thread(session_route, _lesson_silo, sk or None)
    if memory_route.replaces:
        return web.json_response({"ok": False, "outcome": "unsupported"})
    memory_refusal = await _prepare_member_lesson_store(_lesson_silo)
    if memory_refusal is not None:
        return memory_refusal
    _lesson_mem = (
        await asyncio.to_thread(ContextBuilder.get_memory_for, memory_store=_lesson_silo)
        if _lesson_silo
        else _get_memory(state)
    )
    vs = _lesson_mem.vector_store
    if vs is None or (
        vs.algorithm_version != "v2" and not await asyncio.to_thread(vs.has_any_decodable_lesson)
    ):
        return web.json_response({"ok": False, "outcome": "unsupported"})
    try:
        outcome = await asyncio.to_thread(
            vs.update_lesson_trigger, rule, repo_scope, trigger=trigger_value
        )
    except ValueError as exc:
        return web.json_response({"error": str(exc), "code": "validation_error"}, status=400)
    if outcome == "updated":
        from kiro_crew import lesson_triggers_runtime

        lesson_triggers_runtime.invalidate(vs)
        state.push_refresh("lessons")
        if not _lesson_silo:
            emit_lessons_changed(LESSON_UPDATED, LESSON_SOURCE_USER)
    return web.json_response({"ok": outcome in ("updated", "unchanged"), "outcome": outcome})


# ``LESSON_LIST_LIMIT`` / ``LESSON_LIST_LIMIT_MAX`` (the ``GET /api/lessons``
# window) are imported from ``validation.py`` beside the tool schema that
# advertises them. Both branches of the handler apply the window, so the
# vector-store and JSONL tiers cannot disagree about the bound.


def _lesson_list_page(query: Mapping[str, str]) -> tuple[int, int] | web.Response:
    """``(limit, offset)`` from the ``GET /api/lessons`` query, or the 400.

    ``limit`` is clamped into ``[1, LESSON_LIST_LIMIT_MAX]`` and ``offset`` by
    the shared ``clamp_query_offset`` rather than refused, because the body
    echoes both effective values back and the clamp is therefore never silent.
    The offset ceiling matters: the vector tier binds the offset as a SQLite
    parameter, and a value past the 64-bit range raises there instead of
    yielding an empty page. A non-integer is refused: the caller asked for a
    page it did not get, and defaulting would return the first page under a
    shape the caller cannot distinguish from the one it wanted.
    """
    try:
        limit = int(query.get("limit", str(LESSON_LIST_LIMIT)))
        offset = int(query.get("offset", "0"))
    except (ValueError, TypeError):
        return web.json_response(
            {"error": "limit/offset must be integers", "code": "invalid_pagination"}, status=400
        )
    return (max(1, min(limit, LESSON_LIST_LIMIT_MAX)), clamp_query_offset(offset))


def _lesson_scope_selector(stored: object) -> str | None:
    """The ``DELETE /api/lessons`` ``repo_scope`` selector that names ONE row.

    A lesson's identity is the pair ``(rule, repo_scope)``, so a list that
    omits the scope shows two same-rule rows in two scopes as indistinguishable
    duplicates -- and a delete sent without the selector removes both. This
    answers, per row, the selector the delete route defines:

    * ``""`` for an unscoped (global) row -- the route's explicit-global
      selector, so a delete of the global row leaves a same-rule scoped row.
    * the canonical fragment for a scoped row -- the delete compares
      canonically on both sides, so the folded form round-trips onto the row
      and only that row.
    * ``None`` for a row whose stored scope is PRESENT but unusable (an
      imported ``/``, a blank string, a non-string). Both stores classify such
      a row as scoped-but-broken and a scope-selective delete never claims it,
      while the route refuses the raw value as a selector -- so echoing it
      would make the row undeletable from the UI. ``None`` tells the client to
      send no selector, which is the unselective path both stores keep open so
      junk rows stay deletable.

    The classification is the stores' own: ``None`` is global (``learn.py``
    ``remove`` guards on ``is not None``; the vector store's
    ``_lesson_scope_unusable`` answers False for a null), and anything else is
    judged by :func:`scope_is_admissible`, the same predicate both stores use.

    The selector must round-trip byte-exact to name its row, so it cannot be
    rewritten -- but it is still a stored string leaving through this handler,
    and every such string goes through the shared redaction chain. A fragment
    the chain would alter carries a credential shape, and echoing it raw to
    make the row selectable is the one trade this surface must not make: it is
    withheld (``None``) instead, so the row reads as unusable and stays
    reachable only through the unselective delete, exactly like a broken
    scope. A fragment the chain leaves alone is emitted as-is.
    """
    if stored is None:
        return ""
    if not scope_is_admissible(stored):
        return None
    selector = canonical_scope(stored)
    if selector is None:
        return None
    # A control character (an escape sequence, a C0/C1 byte) inside the
    # fragment is refused outright: the redaction chain scans the text as
    # stored, so a credential split by an embedded escape would pass it whole
    # and be reassembled by any terminal or renderer that strips the controls.
    # Nothing a user names a repository by contains one, so withholding costs
    # no real row.
    if any(ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F for ch in selector):
        return None
    if refuses(selector, _redact_memory_field):
        return None
    return selector


async def api_lessons(request: web.Request) -> web.Response:
    """GET /api/lessons — one bounded window of lessons, oldest-first, plus its size.

    Query: ``limit`` (default ``LESSON_LIST_LIMIT``, at most
    ``LESSON_LIST_LIMIT_MAX``) and ``offset`` (rows skipped from the NEWEST
    end, default 0). Body: ``lessons`` (the window), ``total`` (every live
    lesson in the store this caller is bound to), ``truncated`` (``True`` when
    the body does not carry every one of them), the effective ``limit`` /
    ``offset``, and ``swept`` / ``swept_dropped`` for the internal caller while a
    contradiction-sweep notice is pending. The counts exist because this is the only lesson surface that
    ever omits rows without a reader that could notice: injection reports its
    omissions inline, the memory graph reads the population, the CLI is
    unbounded -- and ``learn_list`` renders this body verbatim, so a store past
    the cap showed the model a subset with nothing to say so. ``learn_add``'s
    ``deduped`` outcome sends the model here to find the stored wording it
    lost to, and an older dedup winner sits exactly outside the newest window.

    The vector tier selects its newest rows, so ``offset`` walks back in time.
    The JSONL tier appends workspace rows after global rows before taking the
    window, so a workspace union is not strictly the newest rows across both
    stores.
    """
    # Lessons steer the owner's agent turns: another dashboard session (one that
    # is neither the owner nor a teammate) holds the same empty app claim and
    # would otherwise pass as "the operator's browser" below.
    denied = await require_owner_for_dashboard_caller(request, "lessons.list")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    # Parsed before any store is resolved: a 400 should not have paid for a
    # silo's first ``init()``.
    page = _lesson_list_page(request.query)
    if isinstance(page, web.Response):
        return page
    limit, offset = page

    def _page_body(data: list[dict], total: int, **extra: Any) -> web.Response:
        return web.json_response(
            {
                "lessons": data,
                "total": total,
                "truncated": len(data) < total,
                "limit": limit,
                "offset": offset,
                **extra,
            }
        )

    # Block lesson reads only for temporary sessions (blocks_reads=True).
    # Incognito sessions can read lessons (memory context is already injected).
    # The empty page is marked so a reader can tell "withheld" from "none saved".
    if _blocks_reads_session(state, request) or await closed_dashboard_session_blocks_reads(
        state, request
    ):
        sk = request.headers.get("X-Session-Key", "")
        _sel().log_api_access(
            caller=sk,
            operation="lessons.list",
            outcome="denied",
            source="dashboard",
            resources=sk,
        )
        return _page_body([], 0, lessons_withheld="memory_reads_disabled")
    workspace = request.query.get("workspace")

    def _safe_lesson(
        rule: object,
        category: object,
        ts: object,
        negative: object = None,
        repo_scope: object = None,
        *,
        tier: tuple[str, str | None] | None = None,
        applies: object = None,
        source: object = None,
        key: object = None,
    ) -> dict:
        """One sanitization chokepoint for every branch of this endpoint.

        *source* is the row's write origin (``user_explicit`` for a lesson saved
        on purpose through ``learn_add``, the dashboard or the CLI,
        ``consolidation`` for one extracted from chat history, and so on). It is
        reported only when the store recorded one, so a reader can tell a lesson
        saved on purpose from one the extractor inferred.

        *tier* names the JSONL file a row was read from -- ``("global", None)``
        or ``("workspace", <name>)`` -- and is emitted as the ``scope`` /
        ``workspace`` selectors ``DELETE /api/lessons`` uses to pick that file.
        The JSONL list is a UNION of the global file and the active workspace's,
        while the delete defaults to the global file, so a workspace row deleted
        without its tier would leave the row and remove a same-text global one
        instead. Vector rows pass no tier: the delete reaches the vector store
        whatever ``scope`` says, so there is nothing to select.

        Lesson rows can carry consolidation (LLM) or import output: normalize
        the category through the shared helper (display policy, strict=False)
        so this surface cannot drift from the write-path rules, and redact
        BOTH prose fields via the shared chain like every other agent-derived
        string this handler returns -- an imported row can carry a credential
        in either field. The JSONL store loads ``rule`` without type
        validation, so a malformed row can carry a non-string here; stringify
        before the redaction rather than crashing the endpoint.
        """
        if not isinstance(rule, str):
            rule = str(rule)
        normalized_category = normalize_lesson_category(category, strict=False)
        safe_rule = _redact_memory_field(rule)
        safe_category = _redact_memory_field(normalized_category)
        result = {
            "rule": safe_rule,
            "category": safe_category,
            "ts": ts,
            "repo_scope": _lesson_scope_selector(repo_scope),
        }
        # A rule the redaction changed is shown with a placeholder in it. Editing
        # that text would store the placeholder, so the row says it cannot be
        # edited; the edit route also refuses it, since the text matches no row.
        if safe_rule != rule:
            result["rule_editable"] = False
        if tier is not None:
            result["scope"] = tier[0]
            if tier[1] is not None:
                result["workspace"] = tier[1]
        # Only an AUTHORED tier is reported. A row nobody tiered is served as a
        # standing rule, so emitting a value for it would name a distinction the
        # injection path does not make, and the key's absence is what says "this
        # row carries no author's answer". This is the surface every overflow
        # notice sends the reader to, so a row filed as a finding has to be
        # visible HERE -- without it a rule misfiled as on_topic silently stops
        # arriving and the listing that is supposed to explain it shows nothing.
        authored_applies = _authored_lesson_applies(applies)
        if authored_applies is not None:
            result["applies"] = authored_applies
        if isinstance(source, str) and source.strip():
            result["source"] = _redact_memory_field(source.strip())[:64]
        # A vector row's memory key (``lesson.<hash>``): how a memory.send card
        # names the lesson. A JSONL row has none.
        if isinstance(key, str) and key:
            result["key"] = key
        if contains_volatile_lesson_fact(rule, negative):
            result["withheld_reason"] = "volatile_session_fact"
        return result

    # Read from vector store if it has lessons, else JSONL
    # THE CALLER'S silo, not the global store. This is the agent's only durable
    # memory-write surface, so writing globally let a crew bound to one silo steer
    # every other crew's turns -- and, in the other direction, the crew's own
    # context injects only its silo's lessons, so its correction never reached its
    # own later turns. Falls back to the global store when the session names none,
    # which is where every install wrote before silos existed.
    _lesson_silo, refusal = await resolve_lesson_memory_store(request, state, "lessons.list")
    if refusal is not None:
        return refusal
    list_key = request.headers.get("X-Session-Key", "")
    from kiro_crew.memory_provider.chokepoints import session_route

    memory_route = await asyncio.to_thread(session_route, _lesson_silo, list_key or None)
    if memory_route.replaces:
        from kiro_crew.memory_provider import lesson_routes

        return await lesson_routes.list_page(
            memory_route,
            store=_lesson_silo or "",
            session_key=list_key,
            limit=limit,
            offset=offset,
        )
    memory_refusal = await _prepare_member_lesson_store(_lesson_silo)
    if memory_refusal is not None:
        return memory_refusal
    _lesson_mem = (
        await asyncio.to_thread(ContextBuilder.get_memory_for, memory_store=_lesson_silo)
        if _lesson_silo
        else _get_memory(state)
    )
    vs = _lesson_mem.vector_store
    # Bounded in SQL rather than sliced afterwards. ``get_lessons()`` orders
    # ``updated_at DESC``, so the tail-slice idiom the JSONL branch below uses --
    # correct there, because ``load_all()`` returns file append order -- would
    # select the OLDEST rows here and hide every recent lesson: a lesson saved
    # through ``learn_add`` would be absent from the very next ``learn_list``,
    # which reads as a silently failed write. Passing the window to the store
    # keeps the ordering and the bound in one place and keeps the read from
    # materializing every lesson row (embedding blobs included) to discard all
    # but one page.
    vs_lessons: list[dict] = await asyncio.to_thread(vs.get_lessons, limit, offset) if vs else []
    # ``count_lessons()`` is the raw row count; it sizes ``total`` and nothing
    # else. The tier fallback below is keyed on the vector POPULATION, not on
    # the page, so an empty page past the end of a populated vector store still
    # answers from the vector tier -- with its true total -- and never falls
    # through to the JSONL file, whose rows are a different (superseded) tier.
    vs_total = await asyncio.to_thread(vs.count_lessons) if vs else 0
    if vs_lessons:
        # Deferred import: ``vector_memory`` pulls snowballstemmer plus the
        # optional numpy/faiss imports, and this helper is the handler's only
        # use of it, on one dashboard read path.
        from kiro_crew.lesson_value_decode import UNREADABLE, decode_lesson_value
        from kiro_crew.vector_memory import _lesson_display_text, _lesson_fields_for_row

    data: list[dict] = []
    # Oldest-first, so both branches of this endpoint answer in the same
    # order. Consumers rely on it: the Memory tab takes its recent rows from
    # the TAIL of this list, so a newest-first response would show the oldest
    # of the capped window there.
    for e in reversed(vs_lessons):
        decoded = decode_lesson_value(e["value_json"])
        if decoded is UNREADABLE:
            continue
        # Rendered text for either storage shape: mapping-shaped rows
        # (write_lesson's format and the onboarding import's) would otherwise
        # ship a nested object where the dashboard expects a string. A row with
        # no lesson shape falls back to str() rather than being dropped, so it
        # stays listed and therefore deletable -- delete_lesson needs a
        # substring, and this list is the only surface that can show it. The
        # memory graph applies the same policy for the same reason.
        rule = _lesson_display_text(decoded) or str(decoded)
        fields = _lesson_fields_for_row(decoded, e["key"])
        negative = fields[1] if fields is not None else None
        raw_category = decoded.get("category") if isinstance(decoded, dict) else None
        # The RAW stored value, key-present or not: a legacy string row has
        # nowhere to carry a scope and reads as global, exactly as the
        # store's own ``_lesson_scope`` / ``_lesson_scope_unusable`` read it.
        raw_scope = decoded.get("repo_scope") if isinstance(decoded, dict) else None
        raw_applies = decoded.get("applies") if isinstance(decoded, dict) else None
        data.append(
            _safe_lesson(
                rule,
                raw_category,
                e.get("updated_at", ""),
                negative,
                raw_scope,
                applies=raw_applies,
                source=e.get("source"),
                key=e.get("key"),
            )
        )
    # The population is measured by the rows THIS list renders: everything
    # that decodes (legacy strings and rule-less mappings included, marked
    # withheld), which is what ``has_any_decodable_lesson()`` asks. A page with
    # a rendered row settles it without a scan; a page with none (past the
    # end, or every row on it undecodable) asks the store, so a vector store
    # holding only rows an import or legacy migration left undecodable does
    # not silence the JSONL file the caller's valid corrections still live in.
    vs_populated = bool(data) or (
        vs is not None and vs_total > 0 and await asyncio.to_thread(vs.has_any_decodable_lesson)
    )
    # A member's SQLite database remains its only learned authority even
    # when empty or undecodable; only V1 has a JSONL fallback tier.
    if (vs is not None and vs.algorithm_version == "v2") or vs_populated:
        total = vs_total
    else:
        # The JSONL tier of the store this caller is BOUND to, which for a silo is its
        # own file and never the operator's -- an empty silo answers "no lessons", not
        # "here are the global ones". A silo also takes no workspace union: the two are
        # separate namespaces, so another target's rows are not this store's to show.
        rows = await asyncio.to_thread(lambda: _lesson_jsonl_store(state, _lesson_silo).load_all())
        # Each row keeps the tier it came from, so its delete can be sent back
        # to the same file (see ``_safe_lesson``).
        tiered: list[tuple[Lesson, tuple[str, str | None]]] = [
            (le, ("global", None)) for le in rows
        ]
        if not _lesson_silo:
            # Merge global + workspace-scoped lessons. A session sees only its
            # own slot's workspace, whatever ``?workspace=`` it names. Naming one,
            # and the all-workspaces union -- every configured workspace's rows,
            # so each one stays visible and deletable from the operator's Memory
            # tab -- are for the operator's own BROWSER surface ONLY: no key (or
            # the shared ``dashboard:ui`` key, which names no slot) AND
            # positively authenticated as the dashboard user.
            #
            # ``is_dashboard_user`` is set by the token-auth middleware to
            # ``not app`` on every path that reaches a mixed-internal route
            # like this one, so it is ``True`` only for a pure cookie/session
            # browser caller (the operator) and ``False`` for an app token.
            # Gating on it (rather than on ``internal_auth is not True``) means
            # a keyless APP TOKEN -- which carries no ``internal_auth`` but is
            # not the operator either -- falls through to the per-session branch
            # and, with no resolvable slot, sees the global rows only. A keyless
            # internal-secret agent (``internal_auth`` set) likewise never
            # reaches the union. That keeps workspace data isolated: only the
            # operator's own browser sees every workspace.
            sk = request.headers.get("X-Session-Key", "")
            if not _is_operator_browser(request, sk):
                union = [_get_active_workspace(state, sk)]
            elif workspace:
                union = [workspace]
            else:
                cfg = await asyncio.to_thread(KiroCrewConfig.load)
                union = sorted(cfg.workspaces)
            for ws in union:
                if ws == "default":
                    continue
                # Every workspace row is listed, a same-text global row
                # notwithstanding: the tier fields tell the two apart, and a row
                # this list hides is a row the UI can never delete.
                ws_lessons = await asyncio.to_thread(_load_workspace_lessons, state, ws)
                tiered.extend((le, ("workspace", ws)) for le in ws_lessons)
        total = len(tiered)
        # ``load_all()`` is file append order, so the newest rows are at the
        # TAIL: the window ends ``offset`` rows before it, mirroring the vector
        # tier where ``offset`` also counts back from the newest row.
        end = max(0, total - offset)
        data = [
            _safe_lesson(
                le.rule,
                le.category,
                le.ts,
                le.negative,
                le.repo_scope,
                tier=tier,
                # ``getattr``, not ``le.applies``: this branch renders whatever
                # the JSONL loader produced, and a row from an older file (or a
                # caller passing a lighter row shape) carries no tier attribute at
                # all. Absent reads the same as unstated, which is the tier every
                # row written before the field existed is in -- the same policy
                # the rule/scope reads above already apply to a malformed row.
                applies=getattr(le, "applies", None),
                source=getattr(le, "source", None),
            )
            for le, tier in tiered[max(0, end - limit) : end]
        ]
    from kiro_crew.dashboard.handlers.cron_lesson_supersede import _take_contradiction_notices

    await _stamp_agent_page(request, _lesson_silo, list_key, data)
    swept = _take_contradiction_notices(request, list_key)
    return _page_body(data, total, **(_redact_memory_field(swept) if swept else {}))


async def _stamp_agent_page(
    request: web.Request, store: str, session_key: str, data: list[dict]
) -> None:
    """Stamp *store* for Dreaming when an agent's own page lists a keyed lesson; never raises.

    The page hands the agent every listed lesson's rule and no receipt line names
    it, so the store is stamped (``injection_receipts.stamp_unreceipted``), as a
    ``memory_recall`` answered in a mode other than auto is, and ``retire_unused``
    holds the store's lessons rather than read them as unused. The owner's own
    browser page, a page with no keyed row (past the end, or the JSONL tier) and a
    caller with no session stamp nothing.

    shortcut: the stamp holds every experience of the store for 30 days, as a
    non-auto recall's does; naming the listed keys on a receipt line would hold
    only those, once ``retire_unused`` needs to tell them apart.
    """
    if not (session_key and request.get("internal_auth") is True):
        return
    if not any(row.get("key") for row in data):
        return
    try:
        from kiro_crew import injection_receipts

        await asyncio.to_thread(injection_receipts.stamp_unreceipted, store or None)
    except Exception:  # noqa: BLE001 -- an observation must never fail the page
        logger.debug("lesson page not stamped", exc_info=True)


# Every other api_* handler in this module is an owner surface, so a private
# member's internal call is refused before it runs. These verify and scope
# their own caller instead.
guard_owner_surface_routes(
    globals(),
    member_scoped=frozenset(
        {
            "api_lessons",
            "api_lessons_create",
            "api_lessons_delete",
            "api_lessons_update",
            "api_lessons_trigger",
        }
    ),
)
