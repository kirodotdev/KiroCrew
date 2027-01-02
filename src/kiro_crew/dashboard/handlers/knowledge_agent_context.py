"""The chat context-injection search (ranked cards within a token budget, used by the
dashboard's knowledge picker and command palette), and the routes the agent's knowledge
tools call: the search, adding a document, removing a bot's own source.

Served through :mod:`kiro_crew.dashboard.handlers.knowledge`, which callers and tests import
and patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from functools import partial

from aiohttp import web

from kiro_crew.config.loader import KiroCrewConfig, coerce_config_field, data_home, read_config_text
from kiro_crew.dashboard.body_numbers import body_int
from kiro_crew.dashboard.crew_api_app_turn import (
    grant_allows_knowledge_change,
    knowledge_document_refusal,
)
from kiro_crew.dashboard.external_turns import (
    EXTERNAL_TURN_CODE,
    EXTERNAL_TURN_ERROR,
    external_turn_active,
)
from kiro_crew.dashboard.handlers._shared import (
    read_bounded_json,
    require_owner_for_dashboard_caller,
)
from kiro_crew.dashboard.handlers.knowledge_access import (
    _audited_write,
    _pipeline,
    _sel_log,
    _store,
    destination_reader,
    knowledge_reader,
    knowledge_writer,
    refusal,
)
from kiro_crew.executors import run_in_embed_pool
from kiro_crew.knowledge import agent_search as agent_search_rows
from kiro_crew.knowledge import audience
from kiro_crew.knowledge.agent_source import add_agent_document
from kiro_crew.knowledge.ingestion import _redact
from kiro_crew.knowledge.retrieval import (
    DEFAULT_SEARCH_WEIGHTS,
    HybridRetriever,
    read_search_weights,
    vector_leg,
)
from kiro_crew.validation import LOCAL_KNOWLEDGE_SEARCH_SCHEMA, ValidationError, validate_tool_args

logger = logging.getLogger("kiro_crew.dashboard.handlers.knowledge")

# ---------- Knowledge Fetch (for chat context injection) ----------

KNOWLEDGE_FETCH_TOP_N = 3
KNOWLEDGE_FETCH_MAX_TOKENS = 4096


def _estimate_tokens(text: str) -> int:
    """Rough token estimate: ~4 chars per token for English text."""
    return len(text) // 4


def _build_context_card(result: dict, content: str, tokens: int) -> dict:
    """Build a chat-injection context card with citation fields.

    All user/LLM-derived string fields are passed through ``_redact()``
    (redact_exfiltration_urls + redact_credentials). Source identity
    (``source_type``/``source_name``/``source_uri``) and the per-document
    locator (``file_path`` for folders, ``artifact_slug``/``artifact_name``
    for artifacts) are attached by HybridRetriever (_attach_citation_sources);
    ``section_title``/``chunk_range`` come from the item's stored location.
    Any field is absent (None) when the source type or item does not afford it.
    """
    safe_content = _redact(content) or ""
    return {
        "id": result["id"],
        "title": _redact(result["title"]) or "(untitled)",
        "source": _redact(result.get("source")),
        "source_type": _redact(result.get("source_type")),
        "source_name": _redact(result.get("source_name")),
        "source_uri": _redact(result.get("source_uri")),
        "file_path": _redact(result.get("file_path")),
        "artifact_slug": _redact(result.get("artifact_slug")),
        "artifact_name": _redact(result.get("artifact_name")),
        "section_title": _redact(result.get("section_title")),
        "chunk_range": _redact(result.get("chunk_range")),
        "match_type": result.get("match_type", "keyword"),
        "tokens": tokens,
        "summary": _redact(result.get("summary")) or safe_content[:200],
        "content": safe_content,
    }


def _read_knowledge_config() -> dict:
    """The ``knowledge`` block of the gateway's ``config.json``, or ``{}``.

    Blocking: it stats and reads the gateway's own file under ``data_home()``, and on a
    home whose mount stopped answering that takes as long as the kernel does. So
    ``search_for_context`` runs it with ``asyncio.to_thread``. The path is never the
    request's choice, so the default executor is the lane, not the bounded probe pool
    request-chosen paths use. A missing, unreadable, malformed or wrong-typed file or
    block reads as ``{}``.
    """
    cfg_path = data_home() / "config.json"
    try:
        cfg = json.loads(read_config_text(cfg_path)) if cfg_path.exists() else {}
    except Exception:
        cfg = {}
    if not isinstance(cfg, dict):
        return {}
    knowledge_cfg = cfg.get("knowledge")
    return knowledge_cfg if isinstance(knowledge_cfg, dict) else {}


async def ranked_results(
    request: web.Request,
    query: str,
    limit: int,
    *,
    reader: audience.KnowledgeReader = audience.OWNER,
) -> list[dict]:
    """The knowledge library's ranked rows for *query*, remote sources interleaved.

    Each row is ``HybridRetriever.search``'s, unredacted: the caller redacts what it
    sends. ``search_for_context`` and ``POST /v1/crew/knowledge/search`` both search
    through here. *reader* decides which sources are searched: the owner's page
    reads every source, an app credential reads Global ones only.
    """
    store = _store(request)
    weights = read_search_weights(await asyncio.to_thread(KiroCrewConfig.load))
    embedder = request.app.get("knowledge_embedder")
    if weights[2] > 0.0 and embedder is not None:
        available = await embedder.is_available_async()
        embed_fn, embed_sig = vector_leg(embedder if available else None)
    else:
        embed_fn, embed_sig = None, None
    # Omit weights when at defaults so test doubles with the original signature keep working.
    retriever = (
        HybridRetriever(store, embedder=embed_fn, embed_sig=embed_sig)
        if weights == DEFAULT_SEARCH_WEIGHTS
        else HybridRetriever(store, embedder=embed_fn, embed_sig=embed_sig, weights=weights)
    )
    # HybridRetriever.search runs on an mc-embed worker thread; KnowledgeStore
    # hands each thread its own sqlite connection, so all sqlite
    # access is thread-safe here. mc-embed bulkhead: the query embed occupies
    # the shared model.
    # The reader's hidden sources are read by each statement of the search
    # itself (``knowledge/audience.py``), never listed up front.
    results = await run_in_embed_pool(
        retriever.search, query, limit=limit, scope=audience.scope_for(reader)
    )

    # Remote bedrock_kb sources are queried live under a hard timeout and
    # fail OPEN (empty on any failure), then interleaved by rank inside the
    # shared helper. to_thread keeps the boto round trips off the event
    # loop; the bound lives inside the helper. The deferred import ALSO runs
    # inside the thread: importing boto3 on first use takes long enough to
    # stall every gateway task if it ran on the loop.
    def _augment_in_thread():
        from kiro_crew.knowledge.connectors import bedrock_kb

        return bedrock_kb.augment_with_remote(store, query, limit, results)

    results = await asyncio.to_thread(_augment_in_thread)
    return results


async def search_for_context(request: web.Request) -> web.Response:
    """GET /api/knowledge/search-for-context?q=...&limit=N&slot=<chat>

    Returns top results formatted for chat injection cards. ``slot`` names the
    chat the result goes into; the search then reads only what its agent may.
    Each result includes token count so frontend can show budget.
    """
    owner_denied = await require_owner_for_dashboard_caller(
        request, "knowledge.search_for_context.read"
    )
    if owner_denied is not None:
        return owner_denied
    q = request.query.get("q", "").strip()
    if not q:
        return web.json_response({"error": "q parameter required"}, status=400)

    knowledge_cfg = await asyncio.to_thread(_read_knowledge_config)
    # A hand-edited config.json can carry a wrong-typed fetch_top_n/
    # fetch_max_tokens; coerce them the way the validated loader degrades a
    # mistyped field, so a non-numeric value falls back to the default instead
    # of reaching int() (TypeError) on this read-only GET.
    top_n = coerce_config_field(knowledge_cfg, "fetch_top_n", int, KNOWLEDGE_FETCH_TOP_N)
    max_tokens = coerce_config_field(
        knowledge_cfg, "fetch_max_tokens", int, KNOWLEDGE_FETCH_MAX_TOKENS
    )

    try:
        limit = min(100, max(1, int(request.query.get("limit", top_n))))
    except ValueError:
        limit = top_n

    # A search for a chat (``slot``, empty for a chat not opened yet) reads what
    # that chat's agent may; the owner's search for no chat reads every source;
    # an app or a tool reads its own view.
    reader = await destination_reader(request, request.query.get("slot"))
    results = await ranked_results(request, q, limit, reader=reader)

    cards = []
    total_tokens = 0
    for r in results:
        # _redact() calls redact_exfiltration_urls() + redact_credentials() (see ingestion.py)
        content = _redact(r.get("content", "")) or ""
        tokens = _estimate_tokens(content)
        remaining_budget = max_tokens - total_tokens
        if remaining_budget <= 0:
            break
        if tokens > remaining_budget:
            content = content[: remaining_budget * 4]
            tokens = remaining_budget
        cards.append(_build_context_card(r, content, tokens))
        total_tokens += tokens

    _sel_log("search_for_context", query=_redact(q), results=len(cards))
    return web.json_response(
        {
            "query": _redact(q),
            "results": cards,
            "total_tokens": total_tokens,
            "max_tokens": max_tokens,
        }
    )


async def _session_keeps_nothing(request: web.Request) -> bool:
    """Whether the calling session is incognito or temporary.

    Read from the session's attested execution record (a worker or a sub-agent
    carries the mode of the chat that started it), then from the live session
    the dashboard tracks, the test every memory write takes, then from the saved
    transcript of a dashboard chat whose tab closed while its upload ran.
    """
    from kiro_crew.dashboard.handlers._shared import (
        _is_restricted_session,
        closed_dashboard_session_keeps_nothing,
        member_request_scope,
    )

    scope = await member_request_scope(request)
    execution = scope.execution if scope.verified else None
    if execution is not None and getattr(execution, "memory_mode", "persistent") != "persistent":
        return True
    state = request.app.get("state")
    if state is None:
        return False
    # On the loop, as every other caller runs it: it walks maps the loop changes.
    if _is_restricted_session(state, request):
        return True
    return await closed_dashboard_session_keeps_nothing(state, request)


async def add_agent_document_route(request: web.Request) -> web.Response:
    """POST /api/knowledge/agent-document -- the agent adds one document.

    A document for the Global library is gated on ``knowledge.auto_add_documents``,
    which keeps that library to what the owner asked it to hold. A bot's document
    goes to its own source, which other bots' knowledge searches leave out, so the
    switch does not stop it. Lives on the gateway rather than in the MCP process
    because ingestion needs the pipeline (reader, chunker, extraction pool,
    embedder), which only the gateway holds.
    """
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.agent_document.add")
    if owner_denied is not None:
        return owner_denied
    # A local grant's session adds a document only under the read_write memory setting.
    if (grant_denied := await knowledge_document_refusal(request)) is not None:
        return grant_denied
    pipeline = _pipeline(request)
    if not pipeline:
        return web.json_response(
            {"error": "pipeline not configured", "code": "pipeline_unavailable"}, status=503
        )
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    # What an outside message brought in stays out of every library, Global included.
    if external_turn_active(request.app.get("state"), request.headers.get("X-Session-Key", "")):
        return refusal("agent_document.add", EXTERNAL_TURN_CODE, EXTERNAL_TURN_ERROR)
    # Decided after the body is in, so a grant lost or a chat turned incognito
    # during the upload stops the write.
    # A caller that names no session cannot show it is not a private chat, so it
    # adds nothing, as every memory write refuses it.
    if not request.headers.get("X-Session-Key", "").strip():
        return refusal(
            "agent_document.add", "missing_session_key", "missing X-Session-Key", status=400
        )
    # A bot's document goes to that bot's own source, read from its session.
    member_id, unproven = await knowledge_writer(request)
    if unproven is not None:
        return unproven
    # An incognito or temporary chat, and a worker or child it started, adds
    # nothing to memory, so it adds no document to any library either.
    if await _session_keeps_nothing(request):
        return refusal(
            "agent_document.add",
            "restricted_session",
            "This chat adds nothing to memory or knowledge. Add the document from a "
            "chat that keeps memory.",
        )
    if (
        member_id is None
        and not (await asyncio.to_thread(KiroCrewConfig.load)).knowledge.auto_add_documents
    ):
        return web.json_response(
            {
                "error": "Adding documents to the knowledge library is turned off "
                "(knowledge.auto_add_documents).",
                "code": "auto_add_documents_disabled",
            },
            status=403,
        )
    result = await add_agent_document(
        pipeline,
        title=str(body.get("title") or ""),
        content=str(body.get("content") or ""),
        reason=str(body.get("reason") or ""),
        source_uri=str(body.get("source_uri") or ""),
        member_id=member_id,
    )
    if result.get("status") == "error":
        # A coded error is extraction that cannot run on this host (a harness
        # that is signed out or unavailable): the document was fine, so 503.
        code = result.get("code")
        return web.json_response(
            {"error": result["error"], "code": code or "document_rejected"},
            status=503 if code else 400,
        )
    _sel_log(
        "agent_document.add",
        title=_redact(result.get("title", "")) or "",
        status=result.get("status", ""),
    )
    return web.json_response(result)


def _internal_only(request: web.Request) -> web.Response | None:
    """The refusal for an ``agent-*`` route reached without the internal secret."""
    if request.get("internal_auth") is True:
        return None
    return web.json_response(
        {"error": "internal callers only", "code": "internal_only"}, status=403
    )


async def agent_scope(request: web.Request) -> web.Response:
    """GET /api/knowledge/agent-scope -- which sources the calling tool may read (INTERNAL).

    ``knowledge_list_sources`` and ``knowledge_dedup`` read the library where
    they run, in the MCP server; ``local_knowledge_search`` asks
    ``agent_search`` instead. Who the reader is is decided
    HERE, from the caller's own session (``knowledge_reader``): ``member`` is
    the calling bot, or ``null`` for any other caller, which reads Global only.
    The tool's search reads the hidden sources inside each statement
    (``knowledge/audience.py``), so a source made for another bot a moment ago
    is hidden too. ``may_change`` says whether the caller may change the
    library (``knowledge_dedup`` deletes only when it is true): false for a
    session the gateway cannot vouch for, and for a local grant's session whose
    grant is not ``read_write``.
    """
    if (refused := _internal_only(request)) is not None:
        return refused
    from kiro_crew.dashboard.handlers._shared import member_request_scope

    reader = await knowledge_reader(request)
    scope = await member_request_scope(request)
    # A session the gateway cannot vouch for changes nothing, as knowledge_writer refuses it.
    may_change = (not scope.session or scope.verified) and await grant_allows_knowledge_change(
        request
    )
    return web.json_response({"member": reader.member_id, "may_change": may_change})


#: The body fields an agent search reads. Anything else, a member or an audience
#: included, is dropped: who reads comes from the caller's session alone.
_AGENT_SEARCH_FIELDS = ("query", "limit", "source_id", "namespace")


async def agent_search(request: web.Request) -> web.Response:
    """POST /api/knowledge/agent-search -- ``local_knowledge_search`` (INTERNAL).

    The search runs here, on the gateway's store and its one embedding model, so
    no MCP server process loads a model for it. Who reads is ``knowledge_reader``,
    from the caller's signed session, as ``agent-scope`` decides it: a bot's
    session reads Global and that bot's own sources, any other reads Global. The
    body is validated against the tool's own schema; the search itself is
    :func:`kiro_crew.knowledge.agent_search.answer`.
    """
    if (refused := _internal_only(request)) is not None:
        return refused
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None
    try:
        args = validate_tool_args(
            {k: body[k] for k in _AGENT_SEARCH_FIELDS if k in body},
            LOCAL_KNOWLEDGE_SEARCH_SCHEMA,
        )
    except ValidationError as exc:
        return web.json_response({"error": str(exc), "code": "invalid_arguments"}, status=400)
    scope = audience.scope_for(await knowledge_reader(request))
    answer = await agent_search_rows.answer(
        _store(request),
        request.app.get("knowledge_embedder"),
        args["query"],
        args.get("limit", 3),
        source_id=args.get("source_id") or None,
        namespace=args.get("namespace") or None,
        scope=scope,
    )
    return web.json_response(answer)


async def agent_remove_source(request: web.Request) -> web.Response:
    """POST /api/knowledge/agent-remove-source -- ``knowledge_remove_source`` (INTERNAL).

    A bot removes a source that is for it alone, and nothing else: a Global
    source, another bot's, and a remote (bedrock_kb) one are the owner's to
    remove, on the Knowledge page. Another bot's source reads as absent.
    """
    if (refused := _internal_only(request)) is not None:
        return refused
    # Removing deletes documents, so a local grant's session needs read_write, as to add one.
    grant_denied = await knowledge_document_refusal(
        request, "knowledge.agent_source.remove", "remove a source from"
    )
    if grant_denied is not None:
        return grant_denied
    # One id: the default cap is the bound.
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None
    source_id = str(body.get("source_id") or "")
    reader = await knowledge_reader(request)
    if reader.member_id is None:
        return refusal(
            "agent_source.remove",
            "not_a_bot",
            "Only a bot removes its own sources. The owner removes the rest on the "
            "Knowledge page.",
            source_id=source_id,
        )
    store = _store(request)
    row = await asyncio.to_thread(
        lambda: store.db.execute(
            "SELECT id, name, source_type, audience FROM sources WHERE id = ?", (source_id,)
        ).fetchone()
    )
    if row is None or not audience.may_read_source(reader, row["audience"]):
        # Another bot's source reads as absent, to the caller and in the event alike.
        return refusal(
            "agent_source.remove",
            "unknown_source",
            "not found",
            status=404,
            source_id=source_id,
            member=reader.member_id,
        )
    # The label lives in the agent-writable library, so the registration is read
    # from its sealed attestation, as ``delete_source`` reads it.
    from kiro_crew import aws_consent

    try:
        registered = await asyncio.to_thread(aws_consent.has_source_attestation, source_id)
    except Exception:
        registered = True
    if (
        audience.normalize_audience(row["audience"]) != reader.member_id
        or row["source_type"] == "bedrock_kb"
        or registered
    ):
        return refusal(
            "agent_source.remove",
            "not_own_source",
            "This source is not this bot's own. The owner removes it on the Knowledge page.",
            source_id=source_id,
            member=reader.member_id,
        )
    await _audited_write(
        # "own": an entity this source never mentioned (a bundle import's) stays.
        partial(store.delete_source_cascade, source_id, prune="own"),
        event="agent_source.delete",
        fields={"source_id": source_id, "member": reader.member_id},
    )
    return web.json_response({"status": "deleted", "name": row["name"]})


async def remote_search(request: web.Request) -> web.Response:
    """POST /api/knowledge/remote-search — raw bedrock_kb results (INTERNAL).

    Its one caller was the sandboxed MCP server's remote leg; that leg now runs
    inside ``agent_search`` in this process, so no in-tree caller remains.
    The sandbox seals ``aws_service_consent.json`` with a file-level
    self-bind, which PINS THE INODE — a host-side withdrawal replaces the
    file by atomic rename, so a sandboxed process keeps reading the old,
    still-granted bytes. Consent must therefore be evaluated in THIS
    process, which reads the live keystone store; the MCP process receives
    results, never a consent verdict of its own. Loopback +
    X-Internal-Secret via the mixed-internal registry, and STRICT-internal
    on top: the mixed registry also admits cookie-authenticated browsers,
    but these results are RAW connector output (un-redacted content), so a
    browser session is refused — the dashboard's own surfaces get remote
    results through search-for-context, which redacts.
    """
    if request.get("internal_auth") is not True:
        # Best-effort SEL denial, mirroring every peer internal-auth handler:
        # an ordinary cookie session CAN reach this refusal through the
        # mixed-path middleware, and an unaudited denial is invisible to
        # `kirocrew security events`. Late-binding sel() is the package's
        # standing circular-import exception.
        try:
            import kiro_crew.dashboard.handlers as _pkg

            _pkg.sel().log_api_access(
                caller=request.get("user", "dashboard"),
                operation="knowledge_remote_search",
                outcome="denied",
                source="dashboard",
                resources=request.path,
                error="internal secret required",
            )
        except Exception:
            pass
        return web.json_response(
            {"error": "internal callers only", "code": "internal_only"}, status=403
        )
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        # ``[]`` or a bare scalar is valid JSON but reaches ``.get`` otherwise.
        return web.json_response(
            {"error": "body must be a JSON object", "code": "invalid_json"}, status=400
        )
    query = str(body.get("query") or "").strip()
    try:
        # body_int: JSON ``1e999`` parses as infinity, and plain ``int()`` of it
        # raises OverflowError past this clause; body_int raises ValueError.
        limit = max(1, min(body_int(body.get("limit") or 5), 20))
    except (TypeError, ValueError):
        limit = 5
    source_id = body.get("source_id")
    if not query:
        return web.json_response({"results": []})
    store = _store(request)

    def _run() -> list[dict]:
        from kiro_crew.knowledge.connectors import bedrock_kb

        # The BOUNDED variant: the connector's admission semaphore caps
        # concurrent remote legs and its wall-clock budget cancels laggards —
        # calling the raw search here bypassed both, so repeated MCP searches
        # could queue unbounded threads that keep issuing paid calls after
        # their caller timed out.
        return bedrock_kb.search_remote_sources_bounded(
            store, query, limit, source_id=str(source_id) if source_id else None
        )

    try:
        results = await asyncio.to_thread(_run)
    except Exception as e:
        logger.info("remote-search leg failed open: %s", e.__class__.__name__)
        results = []
    return web.json_response({"results": results})
