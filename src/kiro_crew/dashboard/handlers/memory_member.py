"""Explicit member-scoped recall and owner-directed selected-item copying."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
from typing import Any, Awaitable, Callable, Iterator

from aiohttp import web

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.embeddings import enter_work_phase
from kiro_crew.executors import run_in_embed_pool
from kiro_crew.memory_recall import bound_recall_payload, recall_json, recall_terms
from kiro_crew.memory_recall_filters import parse_filters as parse_recall_filters
from kiro_crew.metrics.feature_usage import recall_payload_hit, record_memory_recalled
from kiro_crew.session_surface import dashboard_surfaced_keys

from ._shared import (
    _admin_store,
    _audit,
    _blocks_reads_session,
    _redact_memory_field,
    _store_unavailable,
    markdown_memory_for_store,
    read_bounded_json,
    requesting_slot_project,
    require_owner_dashboard_request,
    resolve_lesson_memory_store,
    resolve_requested_memory_store,
    resolve_session_memory_mode,
    vector_memory_for_store,
)
from .cron import _is_temporary_transcript, _recognize_session
from .memory import memory_recall_deadline

MAX_SEED_ITEMS = 50
_SEED_KINDS = {"fact", "directive", "episode"}
# The source's record metadata a copy keeps: a fact that expired at the source
# must not come back as current in the target.
_COPIED_METADATA = ("category", "valid_from", "valid_until")
MAX_RECALL_QUERY = 2000
_MARKDOWN_RECALL_LIMIT = 5

logger = logging.getLogger(__name__)


async def _repair_notebook_index(markdown: Any) -> int:
    """Rebuild the V1 notebook FTS index from its files; return the row count after.

    Zero means nothing could be indexed (no notebook files yet, or the database
    itself refuses), which the caller reports as ``index_unavailable``.
    """
    try:
        indexed = await asyncio.to_thread(markdown.rebuild_index)
    except (ValueError, OSError, sqlite3.Error):
        logger.warning("notebook index rebuild failed", exc_info=True)
        return 0
    if not indexed:
        return 0
    try:
        return int(await asyncio.to_thread(markdown.index_row_count) or 0)
    except (ValueError, OSError, sqlite3.Error):
        return 0


_MARKDOWN_SNIPPET_CHARS = 1000
_NOTEBOOK_NOTICE = "Notebook index unavailable; absence of results is not absence of memory."


async def _session_notebook(state: Any, name: str, session: str, markdown: Any) -> Any:
    """The notebook a session with no Bot searches: *markdown*, the store's own, or the one
    of the workspace the session runs in."""
    if not name and markdown is not None and state.context_builder:
        slot = (getattr(state, "_slots", {}) or {}).get(session.split(":", 1)[-1])
        workspace = getattr(slot, "workspace", None)
        if not workspace and state.conversation_log and session:
            metadata = await asyncio.to_thread(state.conversation_log.get_metadata, session)
            workspace = metadata.get("workspace") if isinstance(metadata, dict) else None
        if workspace and workspace != "default":
            markdown = await asyncio.to_thread(state.context_builder.get_memory_for, workspace)
    return markdown


def _no_documents() -> Iterator[tuple[str, str]]:
    return iter(())


def _streamed(markdown: Any) -> Callable[[], Iterator[tuple[str, str]]]:
    """Opens the notebook's documents for the worker that reads them; a read that fails
    there refuses like an unreadable index, never as "none"."""
    from kiro_crew import memory_recall_tools

    def documents() -> Iterator[tuple[str, str]]:
        try:
            yield from markdown.iter_index_documents()
        except (ValueError, OSError, sqlite3.Error):
            raise memory_recall_tools.ToolModeError(
                _NOTEBOOK_NOTICE, "notebook_index_unavailable", 503
            ) from None

    return documents


async def _notebook_documents(markdown: Any) -> Callable[[], Iterator[tuple[str, str]]] | None:
    """What opens the notebook's ``(path, content)`` documents once its index is up to
    date with the files (none when there are no notebook files), or ``None`` when the
    index can be neither read nor rebuilt, which a mode must not answer "none" from."""
    try:
        count = await asyncio.to_thread(markdown.index_row_count)
        if not count:
            count = await _repair_notebook_index(markdown)
        if not count:
            # A readable index of a notebook with no files is empty, not unavailable.
            readable = await asyncio.to_thread(markdown.index_row_count) == 0
            empty = readable and await asyncio.to_thread(markdown.notebook_is_empty)
            return _no_documents if empty else None
        try:
            await asyncio.to_thread(markdown.catch_up_index)
        except (ValueError, OSError, sqlite3.Error):
            # A failed catch-up is the same fault seen later: rebuild once and try again.
            if not await _repair_notebook_index(markdown):
                return None
            await asyncio.to_thread(markdown.catch_up_index)
        return _streamed(markdown)
    except (ValueError, OSError, sqlite3.Error):
        return None


def _error(message: str, code: str, status: int = 400) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


async def _private_tier(request: web.Request, name: str) -> tuple[Any, web.Response | None]:
    if not name:
        return None, _error("Choose a bot's memory.", "member_memory_required")
    try:
        tier = await vector_memory_for_store(request.app["state"], name)
    except (ValueError, OSError, sqlite3.Error):
        return None, _store_unavailable(name)
    if tier is None:
        return None, _store_unavailable(name)
    if tier.algorithm_version != "v2":
        return None, _error(
            "This action is not available for this memory.",
            "member_memory_required",
            409,
        )
    return tier, None


def _owner_dashboard_open(state: Any) -> bool:
    """Whether an owner dashboard socket is open right now."""
    return any(not ws.closed for ws in list(state._owner_ws_clients))


def _memory_recall_keep(
    state: Any, session_key: str, query: str, pending: list, store: str | None = None
) -> "Callable | None":
    """The ``memory.recall`` keep hook for this recall, or ``None`` to return every hit.

    *store* is the name of the store this recall resolved to (``resolve_*_memory_store``),
    threaded onto the decision record so the strip's id popover looks each id up in the
    store it came from rather than always the default one. ``None``/empty is the default
    store.

    ``None`` is the answer for every request that is not an OWNER DASHBOARD one, and
    that restriction is this call site's rather than the seam's. Two reasons, both about
    who is served: the request carries snippets of the member's own recalled memories,
    and the receipt for the decision rides a reply someone is looking at
    (``decisions/outcomes.py`` hands it to ``chat_runner``). A cron turn, a sub-agent, an
    integration and any session whose tab is closed have no such reader.

    The test is membership of ``session_surface.dashboard_surfaced_keys()``, the set
    ``chat_utils._sync_dashboard_slots`` republishes from ``state._slots`` whenever the
    slot table changes. So a CHANNEL-born session with its tab open qualifies -- a
    channel-born slot contributes its channel key -- which is the intended reading: the
    owner is reading that conversation in the dashboard, so the audience the receipt
    needs is there.

    Deliberately NOT ``has_dashboard_surface``, whose first test is a ``dashboard:``
    PREFIX and therefore answers True for a key that merely looks dashboard-born. That
    fallback exists so a genuinely dashboard-born session is recognised before the
    dashboard has published anything, which is right for the gates that ask "could this
    ever be shown". It is wrong here: a retained or archived slot keeps its key and has no
    open tab, so the prefix would send recalled memory for a conversation nobody is
    looking at and stamp a receipt on a reply nobody reads. The published set is emptied
    of a slot the moment it leaves ``state._slots`` -- and an empty set before the
    dashboard publishes fails CLOSED, which is the safe direction for an egress gate.

    Membership alone is not a viewer, though: boot restores and publishes slots before any
    browser connects, and they stay published after the last one closes. So the test also
    needs an open owner dashboard socket (:func:`_owner_dashboard_open`).

    THIS coroutine's loop is captured for the point, because the point runs on the
    executor thread ``run_in_embed_pool`` puts ``recall`` on and submits its one
    ``decide`` await back to a loop. The point's own gates -- consent, the
    ``memory_text`` scope, the sampling bucket, a usable loop -- run inside the hook, so
    building one costs nothing on a request the seam refuses.
    """
    if not session_key or not query.strip():
        return None

    def watched() -> bool:
        return session_key in dashboard_surfaced_keys() and _owner_dashboard_open(state)

    # Checked twice, for two different jobs. HERE it is a cheap refusal that keeps a
    # request the seam will not serve from paying for the gate's import graph at all.
    # The check that GATES the egress is the predicate handed to the hook below, which
    # the point re-reads on the worker thread just before it would send anything: this
    # coroutine runs before the search, and a tab or the last owner dashboard closed
    # during the search ends the watch while a decision built on this answer is still in
    # flight. An egress gate has to be read at the moment of egress.
    if not watched():
        return None
    # Function-local by design, not by habit: `decisions/__init__.py` asks callers to
    # import the package inside the function that uses it, so a request the seam refuses
    # never pays for the gate's import graph -- and without consent that graph is the
    # whole cost of the feature.
    from kiro_crew.decisions.points.memory_recall import keep_hook

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    return keep_hook(
        query,
        session_key=session_key,
        loop=loop,
        owner_turn=True,
        still_watched=watched,
        pending=pending,
        store=store,
    )


async def _record_recall_outcome(
    state: Any, session: str, store: str, payload: dict, lessons: list[str]
) -> None:
    """Write the recall outcome line the shadow report joins on; never raises.

    Only the delivered facts' memory keys and the session's tag, never the query or
    any row text, and only while a memory stage is on. An incognito or temporary
    session writes no line and stamps the store instead
    (:func:`~kiro_crew.injection_receipts.stamp_unreceipted`).
    """
    from kiro_crew import injection_receipts
    from kiro_crew import memory_shadow_trace as trace

    try:
        ids, lesson_count, fact_ranks = trace.recall_ranks(payload, lessons)
        if not ids or not trace.observing():
            return
        mode = await resolve_session_memory_mode(state, session)
        if not injection_receipts.records_session(mode):
            # No outcome line names what this recall delivered, so Dreaming must
            # not read the store's lessons as unused.
            await asyncio.to_thread(injection_receipts.stamp_unreceipted, store)
            return
        injection_receipts.schedule_write(
            injection_receipts.build_outcome_line(
                injection_receipts.RECALL,
                session_key=session,
                store=store,
                ids=ids,
                # The lessons lead; the report ranks the lesson and fact blocks apart.
                lessons=lesson_count,
                fact_ranks=fact_ranks,
            )
        )
    except Exception:  # noqa: BLE001 -- an observation must never fail the recall
        logger.debug("recall outcome not recorded", exc_info=True)


async def _record_recall_use(state: Any, session: str, uses: dict, payload: dict) -> None:
    """Pass the memories an agent's recall returned to the usage buffer; never raises.

    Only rows the final *payload* still carries count: a provider's or the notebook's
    hits merged in can push Crew rows off the bounded tail. The session's own memory
    mode decides, as for the outcome line: an incognito or temporary session records
    nothing.
    """
    from collections import Counter

    from kiro_crew import memory_usage

    if not uses:
        return
    try:
        retrieval = payload.get("retrieval") or {}
        returned = {
            row.get("id")
            for row in (*(retrieval.get("facts") or ()), *(retrieval.get("episodes") or ()))
        }
        lessons = bool(payload.get("lessons_context"))

        def sent(ident: str) -> bool:
            return ident in returned or (lessons and ident.startswith("key:lesson."))

        uses = {
            key: (store, Counter({i: n for i, n in counts.items() if sent(i)}))
            for key, (store, counts) in uses.items()
        }
        memory_usage.keep(uses, await resolve_session_memory_mode(state, session))
    except Exception:  # noqa: BLE001 -- an observation must never fail the recall
        logger.debug("recall use not recorded", exc_info=True)


#: Context budget for the recall response. Named because the bounding runs TWICE on this
#: path -- once before the receipt is committed and once inside the serializer -- and two
#: literals could drift into a receipt bounded to a different budget than the response.
_RECALL_CONTEXT_CAP = 3000


async def _commit_and_record_recall(session: str, pending: list, payload: dict) -> None:
    """Commit the recall decision receipt for the finished *payload*, then count the recall.

    Both recall paths (Crew's own memory and a provider that replaces it) end here.
    """
    if pending:
        from kiro_crew.decisions.points.memory_recall import commit_receipt

        # ONE writer, handed the finished response. Every condition a receipt depends on
        # -- something held, something delivered, a request still live -- is checked
        # inside it rather than here, because three separate call sites have leaked a
        # receipt for a recall nobody received and each time the guard sat beside the
        # call instead of in it. There is nothing left to get right at this line.
        await asyncio.to_thread(commit_receipt, session, pending, payload=payload)
    # After the answer is final; never changes it (record_* swallows its own errors).
    record_memory_recalled("tool", hit=recall_payload_hit(payload))


def _filters_refused() -> web.Response:
    """The refusal of a recall filter on any mode but ``auto``."""
    return _error("kind, since, until and as_of apply to mode=auto only.", "invalid_memory_query")


async def _stamp_mode_recall(
    request: web.Request, name: str, session: str, response: web.Response
) -> None:
    """Stamp *name* for Dreaming after an agent's recall in a mode other than auto; never raises.

    A lesson reaches a model by four exits: the prompt build (which stamps or
    receipts it in ``turn_message``), an agent's own ``learn_list`` page (which
    stamps in ``api_lessons``), a pinned lesson sent whole after a compaction or
    mid-turn (which stamps in ``pinned_memory._send``) and a ``memory_recall``
    result. Auto mode writes
    its outcome line in :func:`_record_recall_outcome`; every other mode writes none,
    so its answer stamps the store instead and ``retire_unused`` holds the store's
    lessons rather than read them as unused. Only an agent's own recall counts, as on
    the auto path, and only an answer that was delivered (status 200).
    """
    if not (session and request.get("internal_auth") is True and "store" not in request.query):
        return
    if response.status != 200:
        return
    try:
        from kiro_crew import injection_receipts

        await asyncio.to_thread(injection_receipts.stamp_unreceipted, name)
    except Exception:  # noqa: BLE001 -- an observation must never fail the recall
        logger.debug("mode recall not stamped", exc_info=True)


async def _answer_tool_mode(
    state: Any, name: str, session: str, mode: str, query: str, filtered: bool
) -> web.Response:
    """One already-authorized recall in a ``memory_recall_tools`` mode.

    The caller has passed every gate ordinary recall runs, and *name* is the store
    resolved from its session. The rows are redacted before the reply is bounded.
    *filtered* says the request carried a recall filter, well formed or not.
    """
    from kiro_crew import memory_recall_tools

    if mode not in memory_recall_tools.MODES:
        return _error(
            "mode must be one of " + ", ".join(memory_recall_tools.MODES) + ".",
            "invalid_memory_query",
        )
    if filtered:
        return _filters_refused()
    try:
        tier = await vector_memory_for_store(state, name)
        if tier is None:
            return _store_unavailable(name)
        documents = None
        if tier.algorithm_version != "v2":
            # Ordinary recall also reads this memory's notebook, so a mode reads it too:
            # "none" is a statement about all of this session's memory only then.
            markdown = await _session_notebook(
                state, name, session, await markdown_memory_for_store(state, name)
            )
            if markdown is None or markdown._memory_version != 1:
                return _error(
                    f"mode={mode} needs a Bot's memory; this session's memory supports mode=auto.",
                    "memory_mode_not_supported",
                    409,
                )
            documents = await _notebook_documents(markdown)
            if documents is None:
                return _error(_NOTEBOOK_NOTICE, "notebook_index_unavailable", 503)
        project = requesting_slot_project(state, session)
        result = await run_in_embed_pool(
            memory_recall_tools.run,
            tier,
            mode,
            query,
            str(project) if project else None,
            _redact_memory_field,
            documents,
        )
    except memory_recall_tools.ToolModeError as exc:
        return _error(str(exc), exc.code, exc.status)
    except (ValueError, OSError, sqlite3.Error):
        return _store_unavailable(name)
    # Not ASCII-escaped, like ordinary recall: an escaped body can be twice the bounded text.
    return web.json_response(
        {"store": name, **result}, dumps=functools.partial(json.dumps, ensure_ascii=False)
    )


@memory_recall_deadline
async def api_memory_recall(request: web.Request) -> web.Response:
    """GET /api/memory/recall: explicit recall from the caller's V1 or V2 store."""
    state = request.app["state"]
    if "store" in request.query:
        name, refusal = await resolve_requested_memory_store(request, state, "memory.recall")
    else:
        # Authenticate BEFORE consulting the session header. A regular browser
        # token cannot borrow a member identity by inventing X-Session-Key.
        if request.get("internal_auth") is not True:
            refusal = await require_owner_dashboard_request(request, "memory.recall")
            if refusal is not None:
                return refusal
        key = request.headers.get("X-Session-Key", "")
        refusal = await _recognize_session(
            state,
            key,
            "memory.recall",
            blocks_persisted_mode=_is_temporary_transcript,
            memory_route=True,
        )
        if refusal is not None:
            return refusal
        if _blocks_reads_session(state, request):
            return _error(
                "Memory reads are disabled for this session.", "memory_reads_disabled", 403
            )
        try:
            name, refusal = await resolve_lesson_memory_store(request, state, "memory.recall")
        except (ValueError, OSError):
            return _error("The member's recorded memory is unavailable.", "store_unavailable", 503)
    if refusal is not None:
        return refusal
    mode = request.query.get("mode", "auto")
    query = request.query.get("q", "").strip()
    if mode != "open" and (not query or len(query) > MAX_RECALL_QUERY):
        return _error("A query of 1–2000 characters is required.", "invalid_memory_query")
    filters, filter_warning = parse_recall_filters(request.query)
    from kiro_crew.memory_provider import chokepoints as _memory_provider
    from kiro_crew.memory_provider import recall as _provider_recall

    session = request.headers.get("X-Session-Key", "")
    memory_route = await asyncio.to_thread(_memory_provider.session_route, name, session or None)
    if mode != "auto":
        if memory_route.replaces or memory_route.augments:
            # A mode reads Crew's store only, so it answers where that store is all
            # of the session's memory: a provider's rows are not in the read.
            does = "replaces" if memory_route.replaces else "adds to"
            return _error(
                f"mode={mode} is not supported while a memory provider {does} Crew's memory; "
                "use mode=auto.",
                "memory_mode_not_supported",
                409,
            )
        # Read off the request: a malformed filter parses to no filter at all.
        filtered = any(request.query.get(key) for key in ("kind", "since", "until", "as_of"))
        if mode == "open":
            if filtered:
                return _filters_refused()
            from .memory_recall_open_route import open_response

            answer = await open_response(request, state, name, vector_memory_for_store)
        else:
            answer = await _answer_tool_mode(state, name, session, mode, query, filtered)
        # A lesson reaches a model only through the prompt build or a memory_recall
        # result; this is the one stamp for every mode but auto, so a new mode cannot skip it.
        await _stamp_mode_recall(request, name, session, answer)
        return answer
    if memory_route.replaces:
        # Every candidate comes from the provider; Crew's stores are not opened.
        project = requesting_slot_project(state, session)
        provider_pending: list = []
        result = await _provider_recall.replace_result(
            memory_route,
            name,
            query,
            session,
            str(project) if project else None,
            _memory_recall_keep(state, session, query, provider_pending, name),
            filters,
        )
        if filter_warning:
            result["warning"] = filter_warning
        payload = bound_recall_payload(
            _redact_memory_field({"store": name, **result}),
            context_cap=_RECALL_CONTEXT_CAP,
            ensure_ascii=False,
        )
        await _commit_and_record_recall(session, provider_pending, payload)
        return web.json_response(
            payload,
            dumps=lambda body: recall_json(
                body, ensure_ascii=False, context_cap=_RECALL_CONTEXT_CAP
            ),
        )
    enter_work_phase("store_open")
    try:
        vector_unavailable = False
        try:
            tier = await vector_memory_for_store(state, name)
        except (OSError, sqlite3.Error):
            # Readiness/binding checks already ran. Only legacy notebooks may
            # answer without a vector tier; private initialization still refuses.
            notebook = await markdown_memory_for_store(state, name)
            if notebook is None or notebook._memory_version != 1:
                raise
            tier = None
            vector_unavailable = True
        # The same authorized binding selects BOTH tiers. Never use the
        # request's project directory or a caller-provided path as a store.
        markdown = (
            await markdown_memory_for_store(state, name)
            if tier is None or tier.algorithm_version == "v1"
            else None
        )
        if not name and markdown is not None:
            markdown = await _session_notebook(
                state, name, request.headers.get("X-Session-Key", ""), markdown
            )
        if tier is None and (markdown is None or markdown._memory_version != 1):
            return _store_unavailable(name)
        project = requesting_slot_project(state, request.headers.get("X-Session-Key", ""))
        # The decision's outcome is HELD here and committed below, after the recall has
        # come back. `_recall_once` validates the embedding generation after applying the
        # hook and `recall` answers a moved generation by running the whole recall again,
        # so a row written when the answer arrived could describe a subset the store then
        # discarded -- and a retried recall would leave two rows for one tool call.
        decision_pending: list = []
        session = request.headers.get("X-Session-Key", "")
        enter_work_phase("admission")
        # A private collection names the lessons the recall rendered for the shadow
        # trace's outcome line and for the owner's memory graph; it is read only by
        # those two, and opened only while a stage is on or an owner dashboard is
        # open, so a recall with neither pays nothing for it.
        from kiro_crew import injection_receipts, memory_graph_activity
        from kiro_crew import memory_shadow_trace as trace
        from kiro_crew import memory_recall_fallback, memory_usage, recall_pool_v2

        tracing = bool(session) and tier is not None and trace.observing()
        watched = tier is not None and memory_graph_activity.owner_watching(state)
        with (
            (
                injection_receipts.collect() if tracing or watched else contextlib.nullcontext({})
            ) as sink,
            memory_usage.collect() as uses,
        ):
            result = {}
            if tier is not None:
                recall_kwargs: dict[str, Any] = {
                    "cap": 3000,
                    "project_dir": str(project) if project else None,
                    "conversation_id": session,
                }
                filter_kwargs: dict[str, Any] = {} if filters is None else {"filters": filters}

                def full_recall(pending: list) -> Awaitable[dict]:
                    # A child attempt holds its decision apart: it may finish after the
                    # gateway answered instead, and only the answer returned is committed.
                    attempt_pending: list = []
                    # A V2 member store's recall runs in a recall-pool child when one is
                    # warm (`recall_pool_v2`); every other recall runs here.
                    return recall_pool_v2.answer(
                        tier,
                        name,
                        query,
                        filters=filters,
                        keep=_memory_recall_keep(state, session, query, attempt_pending, name),
                        run_here=functools.partial(
                            run_in_embed_pool,
                            tier.recall,
                            query,
                            keep=_memory_recall_keep(state, session, query, pending, name),
                            **recall_kwargs,
                            **filter_kwargs,
                        ),
                        on_accept=functools.partial(pending.extend, attempt_pending),
                        **recall_kwargs,
                    )

                def words_recall(pending: list) -> Callable[[], dict]:
                    # The same recall ranked by keyword alone, for a full one out of time.
                    return functools.partial(
                        tier.recall,
                        query,
                        keep=_memory_recall_keep(state, session, query, pending, name),
                        words_only=True,
                        **recall_kwargs,
                        **filter_kwargs,
                    )

                result = await memory_recall_fallback.answer(
                    full_recall, words_recall, decision_pending, receipts=tracing or watched
                )
        recalled_lessons = list(
            (sink.get(injection_receipts.RECALLED_LESSONS) or {}).get("ids") or ()
        )
        if vector_unavailable:
            result["vector_status"] = "unavailable"
        if filter_warning:
            result["warning"] = filter_warning
        if memory_route.augments:
            # A read-only provider's hits follow Crew's own, under the same cap.
            result = await _provider_recall.augment_result(
                result,
                memory_route,
                name,
                query,
                session,
                str(project) if project else None,
                filters,
            )
        if (
            markdown is not None
            and markdown._memory_version == 1
            # Notebook pages carry no dates, so a timed or non-fact query skips them.
            and (filters is None or filters.wants_notebook)
        ):
            enter_work_phase("notebook")
            rows = []
            index_count = await asyncio.to_thread(markdown.index_row_count)
            if not index_count:
                # Recall is the only road to the notebook now, so an empty or
                # unreadable index would be memory loss, not a degraded search.
                # The index mirrors files that are still on disk: rebuild it
                # from them once before answering.
                index_count = await _repair_notebook_index(markdown)
                if index_count:
                    result["markdown_status_repair"] = "rebuilt"
            result["markdown_status"] = "ready" if index_count else "index_unavailable"
            if index_count:
                search = functools.partial(
                    markdown.search,
                    query,
                    limit=_MARKDOWN_RECALL_LIMIT,
                    match_any=True,
                    strict=True,
                )
                try:
                    rows = await asyncio.to_thread(search)
                except (ValueError, OSError, sqlite3.Error):
                    # A failed query is the same fault seen later: rebuild once
                    # and retry before reporting the index unavailable.
                    rows = []
                    if await _repair_notebook_index(markdown):
                        result["markdown_status_repair"] = "rebuilt"
                        try:
                            rows = await asyncio.to_thread(search)
                        except (ValueError, OSError, sqlite3.Error):
                            result["markdown_status"] = "index_unavailable"
                    else:
                        result["markdown_status"] = "index_unavailable"
            if result["markdown_status"] == "index_unavailable":
                result["recall_notice"] = _NOTEBOOK_NOTICE
            retrieval = dict(result.get("retrieval") or {})
            facts = list(retrieval.get("facts") or [])
            episodes = list(retrieval.get("episodes") or [])
            wanted = recall_terms(query)
            for evidence in facts + episodes:
                body = evidence.get("snippet", evidence.get("text", ""))
                coverage = len(wanted & recall_terms(body)) / max(1, len(wanted))
                # Semantic matches remain useful even without shared wording.
                cosine = (evidence.get("retrieval") or {}).get("cosine")
                semantic = cosine if isinstance(cosine, (int, float)) else 0.0
                evidence["recall_relevance"] = max(0.5, coverage, semantic)
            for row in rows:
                snippet = row["snippet"]
                facts.append(
                    {
                        "id": "markdown:" + row["path"],
                        "source": row["path"],
                        "snippet": snippet[:_MARKDOWN_SNIPPET_CHARS],
                        "snippet_truncated": row.get("snippet_truncated", False)
                        or len(snippet) > _MARKDOWN_SNIPPET_CHARS,
                        "recall_relevance": row.get("relevance", 0.0),
                    }
                )
            retrieval["facts"] = sorted(
                facts, key=lambda row: row["recall_relevance"], reverse=True
            )
            retrieval["episodes"] = sorted(
                episodes, key=lambda row: row["recall_relevance"], reverse=True
            )
            result["retrieval"] = retrieval
    except (ValueError, OSError, sqlite3.Error):
        return _store_unavailable(name)
    enter_work_phase("respond")
    # Bounded BEFORE the commit, not inside the serializer, because bounding is the last
    # thing that changes what the caller receives. `bound_recall_payload` clips the
    # largest text and then drops whole rows off the tail to hold the transport budget,
    # which multibyte content reaches on an ordinary query -- so a receipt committed
    # ahead of it names memories and a saving that never left the process. Running it
    # here and handing the RESULT to the response keeps one payload: `recall_json` bounds
    # an already-bounded payload to itself, which is the same second pass the bounding
    # walk's own comment describes for the post-redaction call.
    kept: dict[str, list[int]] = {}
    payload = bound_recall_payload(
        _redact_memory_field({"store": name, **result}),
        context_cap=_RECALL_CONTEXT_CAP,
        ensure_ascii=False,
        kept=kept,
    )
    await _commit_and_record_recall(session, decision_pending, payload)
    if session and request.get("internal_auth") is True and "store" not in request.query:
        await _record_recall_outcome(state, session, name or "", payload, recalled_lessons)
        # Only an agent's own recall counts; a dashboard search or Test recall does not.
        await _record_recall_use(state, session, uses, payload)
    if watched:
        # The graph keys a node by its stored id, so the frame takes the stored ids of
        # the rows the reply kept, by position: two stored ids can redact to one text.
        # The activity worker redacts them for the browser.
        source = result.get("retrieval") or {}
        delivered = {group: [source[group][i] for i in at] for group, at in kept.items()}
        stored = memory_graph_activity.recalled_ids({"retrieval": delivered})
        # Bounding can drop the whole lesson block; its lessons then never reached the caller.
        lessons = list(recalled_lessons) if payload.get("lessons_context") else []
        memory_graph_activity.announce(
            state,
            name or "",
            memory_graph_activity.RECALL,
            lessons + stored,
        )
    return web.json_response(
        payload,
        dumps=lambda body: recall_json(body, ensure_ascii=False, context_cap=_RECALL_CONTEXT_CAP),
    )


def _seed_items(
    items: Any, limit: int = MAX_SEED_ITEMS
) -> tuple[list[tuple[str, str]], web.Response | None]:
    """The explicit ``items`` of a copy request, at most *limit*, validated at the boundary."""
    if not isinstance(items, list) or not 1 <= len(items) <= limit:
        return [], _error(f"Select between 1 and {limit} memory items.", "invalid_seed_items")
    selections: list[tuple[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            return [], _error(
                "Each selection requires a kind and an item id.", "invalid_seed_items"
            )
        kind, identity = item.get("kind"), item.get("id")
        if not isinstance(kind, str) or kind not in _SEED_KINDS or not isinstance(identity, str):
            return [], _error(
                "Each selection requires a valid kind and item id.", "invalid_seed_items"
            )
        if not identity or len(identity) > 200 or (kind, identity) in selections:
            return [], _error(
                "Item ids must be unique, nonempty and at most 200 characters.",
                "invalid_seed_items",
            )
        selections.append((kind, identity))
    return selections, None


_UNAVAILABLE_REASONS = {
    "source_forgotten": "Forgotten since it was selected.",
    "source_changed": "Changed since it was reviewed, so it was not copied.",
    "kind_mismatch": "The selected kind does not match this memory.",
    "metadata_unreadable": "Its validity window could not be read, so it was not copied.",
    "receipt_unreadable": "The copy could not be confirmed for undo, so it was not kept.",
}


def _unavailable(code: str, identity: str) -> dict[str, str]:
    """A source row that cannot be copied: it fails alone, with a code and a reason."""
    return {
        "outcome": "unavailable",
        "code": code,
        "reason": _UNAVAILABLE_REASONS[code],
        "id": identity,
    }


def _copied_metadata(tier: Any, kind: str, identity: str) -> tuple[dict[str, str], str]:
    """The source row's metadata a copy keeps, and the row's metadata status.

    Only a missing metadata row means the defaults. A read that fails raises:
    copying without the window could bring back a fact that expired.
    """
    from kiro_crew.memory_record_metadata import get_record_metadata, record_id_for

    with tier._db_lock:
        meta = get_record_metadata(tier.db, record_id_for(kind, identity))
    # Every field is sent, an empty window too, so a copy written over a
    # forgotten row never keeps that row's old window or category.
    kept = {key: str(meta.get(key) or "") for key in _COPIED_METADATA}
    if not kept["category"]:
        # The default the metadata layer gives a row with none.
        kept["category"] = "episode" if kind == "episode" else identity.split(".")[0]
    return kept, str(meta.get("status") or "active")


def read_copy_source(
    source_tier: Any, kind: str, identity: str, revision: str | None = None
) -> dict[str, Any]:
    """One source row a copy reads, with its metadata, in one source snapshot.

    Returns ``{"row", "metadata"}`` for a row that can be copied, else
    ``{"unavailable": code}``. With *revision* (the record a person reviewed, as
    ``memory_edit`` fingerprints it), a row that changed since is not copied
    (``source_changed``), checked in the same snapshot the copied row is read in.
    Reads only, with no target transaction open.
    """
    from kiro_crew import memory_edit as edit

    if kind != "episode" and (identity.startswith("lesson.") != (kind == "directive")):
        return {"unavailable": "kind_mismatch"}
    try:
        # Holding the lock keeps both reads on the shared connection, inside
        # the one read transaction.
        with source_tier._db_lock, edit._read_snapshot(source_tier):
            row = (
                source_tier._get_episodic(identity)
                if kind == "episode"
                else source_tier.get_semantic(identity)
            )
            if row is None:
                return {"unavailable": "source_forgotten"}
            if revision is not None:
                current = list(edit._rows(source_tier, edit._query({}), [(kind, identity)]))
                if not current or current[0]["revision"] != revision:
                    return {"unavailable": "source_changed"}
            metadata, status = _copied_metadata(source_tier, kind, identity)
    except sqlite3.DatabaseError as exc:
        from kiro_crew.memory_copy_job import retryable

        if retryable(exc):
            # Busy, locked or I/O: a later try can read it, so the group stays pending.
            raise
        # A broken source database (corruption, "file is not a database"): not one
        # bad row but an unreadable source. Raise so the scheduler stops the copy
        # as source_gone, rather than settling every row as failed and marking done.
        raise
    except ValueError:
        # One row's stored metadata could not be decoded: that row fails; the group goes on.
        logger.warning("source metadata for %s could not be read", identity, exc_info=True)
        return {"unavailable": "metadata_unreadable"}
    if row.get("is_deleted") or status != "active":
        return {"unavailable": "source_forgotten"}
    return {"row": dict(row), "metadata": metadata}


def copy_source_row(
    target_tier: Any,
    source_name: str,
    kind: str,
    identity: str,
    read: dict[str, Any],
    **write: Any,
) -> dict[str, Any]:
    """Write one row *read_copy_source* read into the target, without overwrite.

    *write* passes on to ``seed_item_if_absent`` (a copy job's id, receipt
    callback and post-commit list). Returns the seed result.
    """
    from kiro_crew.vector_memory_member import CopyReceiptError

    if "unavailable" in read:
        return _unavailable(read["unavailable"], identity)
    try:
        return target_tier.seed_item_if_absent(
            read["row"],
            source_store=source_name,
            source_id=identity,
            kind=kind,
            metadata=read["metadata"],
            **write,
        )
    except CopyReceiptError:
        logger.warning("copy of %s rolled back", identity, exc_info=True)
        return _unavailable("receipt_unreadable", identity)


async def copy_stores(
    request: web.Request, body: dict, action: str
) -> tuple[tuple[str, str, Any, Any] | None, web.Response | None]:
    """The owner checks every copy request passes, and the two stores it names.

    The target is a bot's own V2 memory, owned by this owner, that no memory
    provider replaces; the source is any other store the owner may read.
    Returns ``(target, source_name, target_tier, source_tier)``.
    """
    from kiro_crew.dashboard.handlers.memory_provider import provider_active_refusal

    target, refusal = await _admin_store(request, action, body)
    if refusal is not None:
        return None, refusal
    refusal = await provider_active_refusal(target or "")
    if refusal is not None:
        return None, refusal
    if not isinstance(body.get("source_store"), str) or not body["source_store"].strip():
        return None, _error("Choose the source memory explicitly.", "invalid_seed_source")
    source, refusal = await _admin_store(
        request, f"{action}.source", {"store": body["source_store"]}
    )
    if refusal is not None:
        return None, refusal
    if source == target:
        return None, _error("Choose a different source memory.", "same_memory_store")
    target_tier, refusal = await _private_tier(request, target)
    if refusal is not None:
        return None, copy_unavailable(target) if refusal.status == 503 else refusal
    try:
        source_tier = await vector_memory_for_store(request.app["state"], source)
    except (ValueError, OSError, sqlite3.Error):
        return None, copy_unavailable(source or "default")
    if source_tier is None:
        return None, copy_unavailable(source or "default")
    return (target, source or "default", target_tier, source_tier), None


def copy_unavailable(store: str) -> web.Response:
    """The 503 for a store a copy cannot open, naming it only in a ``store`` field.

    The page names the store by its bot's display name, or as "the source
    memory" when the stores list does not hold it, never by this key.
    """
    return web.json_response(
        {
            "error": "A memory store this copy uses could not be opened. Try again in a moment.",
            "code": "store_unavailable",
            "store": store or "default",
        },
        status=503,
    )


async def api_memory_seed(request: web.Request) -> web.Response:
    """POST /api/memory/seed copies explicit items (at most 50) into a bot's
    memory, without overwrite.

    The source is never changed, a row the target already has is skipped,
    and a source row forgotten since it was selected fails alone. A copy of
    any size, with progress and whole-run undo, is a copy job instead
    (``handlers/memory_copy_jobs.py``).
    """
    refusal = await require_owner_dashboard_request(request, "memory.seed")
    if refusal is not None:
        return refusal
    body, refusal = await read_bounded_json(request, max_bytes=16384)
    if refusal is not None:
        return refusal
    assert body is not None
    selections, refusal = _seed_items(body.get("items"))
    if refusal is not None:
        return refusal
    stores, refusal = await copy_stores(request, body, "memory.seed")
    if refusal is not None:
        return refusal
    assert stores is not None
    target, source_name, target_tier, source_tier = stores

    def copy_selected() -> list[dict[str, Any]] | None:
        # Read and validate the entire selection before writing any item. A stale
        # selection is a conflict, never a request to copy an empty replacement.
        reads: list[dict[str, Any]] = []
        for kind, identity in selections:
            try:
                reads.append(read_copy_source(source_tier, kind, identity))
            except Exception as exc:  # noqa: BLE001 -- reported on its item below
                reads.append({"read_error": exc})
        # A row whose stored metadata cannot be decoded still fails alone.
        if any(read.get("unavailable") in ("source_forgotten", "kind_mismatch") for read in reads):
            return None
        outcomes: list[dict[str, Any]] = []
        stopped = False
        for (kind, identity), read in zip(selections, reads):
            details = {"kind": kind, "source_id": identity}
            if stopped:
                outcomes.append(
                    {
                        **details,
                        "id": identity,
                        "outcome": "not_attempted",
                        "reason": "Not attempted because an earlier copy could not be confirmed.",
                    }
                )
                continue
            try:
                if "read_error" in read:
                    raise read["read_error"]
                result = copy_source_row(target_tier, source_name, kind, identity, read)
            except Exception as exc:
                # Each store helper commits its own item. A later failure cannot
                # erase earlier success, and the failing commit itself may be
                # uncertain. Return every selection with its honest outcome.
                stopped = True
                result = {
                    "id": identity,
                    "outcome": "unconfirmed",
                    "reason": (
                        f"Copy could not be confirmed: {str(exc)[:240]}. "
                        "Refresh this item before retrying."
                    ),
                }
            result.pop("revision", None)
            if result["outcome"] == "kept_own":
                # This route reports only whether the target has the key or episode.
                result["outcome"] = "existing"
            outcomes.append({**details, **result})
        return outcomes

    try:
        results = await asyncio.to_thread(copy_selected)
    except (ValueError, OSError, sqlite3.Error, RuntimeError):
        return _store_unavailable(target)
    if results is None:
        return _error(
            "A selected memory changed or is no longer available. Refresh the source.",
            "seed_source_changed",
            409,
        )
    imported = sum(result["outcome"] == "imported" for result in results)
    existing = sum(result["outcome"] == "existing" for result in results)
    failed = [
        {
            "kind": result["kind"],
            "id": result["source_id"],
            "reason": (result["code"] if result["outcome"] == "unavailable" else result["outcome"]),
        }
        for result in results
        if result["outcome"] not in {"imported", "existing"}
    ]
    partial = any(result["outcome"] in {"unconfirmed", "not_attempted"} for result in results)
    resources = f"{source_name}->{target}:{imported}/{existing}/{len(failed)}"
    await _audit(request, "memory.seed", "partial" if partial or failed else "ok", resources)
    return web.json_response(
        _redact_memory_field(
            {
                "store": target,
                "source_store": source_name,
                "results": results,
                "partial": partial,
                "imported": imported,
                "existing": existing,
                "failed": failed,
            }
        )
    )
