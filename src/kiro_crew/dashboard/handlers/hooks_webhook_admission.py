"""The checks every inbound webhook call passes before its body is trusted, in order.

Kill switch, throttle, bearer, a paused token, the token's kind, the bounded raw body, the
signature. ``POST /api/hooks/agent`` and ``POST /api/hooks/send`` both start here, so the
order and the answers cannot differ between them.

:mod:`kiro_crew.dashboard.handlers.hooks` is this module's facade: callers and tests import
and patch every name through it (:mod:`kiro_crew._facade_mirror`). This module never imports
the facade.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

from aiohttp import web

from kiro_crew import webhooks
from kiro_crew.dashboard.handlers.hooks_scripts import _sel
from kiro_crew.dashboard.handlers.hooks_webhook_intake import (
    _HOOK_BODY_MAX_BYTES,
    _HookBodyTooLarge,
    _read_hook_body,
    _verify_hook_signature,
    _verify_hook_token,
)

logger = logging.getLogger("kiro_crew.dashboard.handlers.hooks")


@dataclass(frozen=True)
class AdmittedCall:
    """A webhook call that passed every check. ``entry`` is None for the legacy token.

    ``cut_mark`` (``webhooks.cut_mark``) was read before the first check, so a pause or a
    rotation that lands while the checks run is not in it. ``admitted_at`` is when the
    call came in, which a hard Stop of the chat compares (``webhook_inbox``).
    ``signature`` is the signature header the checks entered in the replay set, or
    ``""``; a route that refuses the call before it starts anything hands it to
    ``webhooks.forget_signature`` so the sender's unchanged retry is not a replay.
    """

    source: str
    token_id: str
    entry: dict[str, object] | None
    body: bytes
    cut_mark: str
    admitted_at: float
    signature: str = ""


async def log_refused_call(
    *,
    source: str,
    operation: str,
    token_id: str,
    entry: dict[str, object] | None,
    code: str,
    detail: str,
) -> None:
    """The log rows of an authenticated call refused before it reached a chat or a run.

    One denied audit row naming *code*, and for a token bound to a chat or Bot one
    undelivered row in its recent calls. The caller has counted the refusal.
    """
    _sel().log_api_access(
        caller=source,
        operation=operation,
        outcome="denied",
        source="webhook",
        resources=f"token:{token_id}",
        error=code,
    )
    if entry is None or webhooks.webhook_target(entry) is None:
        return
    await asyncio.to_thread(
        webhooks.run_store().record,
        outcome=webhooks.OUTCOME_UNDELIVERED,
        name=str(entry.get("label") or ""),
        token_id=token_id,
        detail=detail,
        counted=True,
    )


async def admit_webhook_call(
    request: web.Request, operation: str, *, bound: bool
) -> AdmittedCall | web.Response:
    """Admit *request*, or the refusal to return. Every refusal is counted.

    *operation* names the route in the audit log. *bound* says which kind of token the
    route takes: one bound to a target, or one that starts agent runs.
    """
    admitted_at = time.time()
    # Kill switch first: when an operator turns webhooks off, nothing about the
    # request should matter — not a valid token, not capacity. Checked before auth
    # so a disabled endpoint cannot be probed for token validity.
    # Every webhook store touch below goes through asyncio.to_thread: these are
    # flock + read-modify-write + fsync operations, and this route is externally
    # callable, so running them inline would let one caller (or a concurrent
    # dashboard token edit holding the same lock) stall the whole gateway loop.
    store = webhooks.token_store()
    try:
        off_at, cuts = await asyncio.to_thread(store.cut_marks)
        switch_on = await asyncio.to_thread(store.is_switch_on)
    except webhooks.WebhookStoreUnreadable:
        # The store exists but cannot be parsed. Reads fail closed rather
        # than reporting an empty store, so answer with the same 503 shape an
        # operator-disabled endpoint uses instead of letting the exception
        # become an unhandled 500. Deliberately not recorded to the run store:
        # that store may be the unreadable one, and recording would attempt the
        # write this refusal exists to prevent.
        _sel().log_api_access(
            caller=request.remote or "unknown",
            operation=operation,
            outcome="denied",
            source="webhook",
            error="webhook store unreadable",
        )
        # Counted here rather than through the run store: the store a record
        # would write to is the one that cannot be read.
        webhooks.count_request(webhooks.METRIC_OUTCOME_UNAVAILABLE)
        return web.json_response(
            {"error": "inbound webhooks are unavailable", "code": "webhooks_unavailable"},
            status=503,
        )
    if not switch_on:
        from kiro_crew.webhook_sources import SOURCE_AGENT, source_refusal

        # A policy refusal reads as a switched-off store; say which one refused.
        by_policy = await asyncio.to_thread(source_refusal, SOURCE_AGENT)
        _sel().log_api_access(
            caller=request.remote or "unknown",
            operation=operation,
            outcome="denied",
            source="webhook",
            error=by_policy or "webhooks disabled by operator",
        )
        await asyncio.to_thread(
            webhooks.run_store().record,
            outcome=webhooks.OUTCOME_DISABLED,
            name="Rejected",
            detail=(
                f"Inbound webhooks: {by_policy}"
                if by_policy
                else "Inbound webhooks are switched off in the dashboard"
            ),
        )
        return web.json_response(
            {"error": "inbound webhooks are disabled", "code": "webhooks_disabled"}, status=503
        )

    # This endpoint is on the token_auth bypass list (it authenticates itself),
    # so unauthenticated attempts reach here from any source that can route to
    # the gateway. Throttle repeated failures per source before doing any work.
    source = request.remote or "unknown"
    if webhooks.auth_throttle_blocked(source):
        _sel().log_api_access(
            caller=source,
            operation=operation,
            outcome="denied",
            source="webhook",
            error="auth failures throttled",
        )
        # The branch the series exists for. The throttle deliberately records
        # nothing -- a disk write per rejected request is what it is avoiding --
        # so without this increment a rotated credential goes silent here
        # exactly while it is still broken.
        webhooks.count_request(webhooks.METRIC_OUTCOME_THROTTLED)
        return web.json_response(
            {"error": "too many failed attempts", "code": "auth_throttled"}, status=429
        )

    # Identify the bearer before reading a body. This route bypasses dashboard
    # auth, so an unknown caller must not be able to allocate even the bounded
    # webhook payload buffer. Successful-use metadata is deliberately deferred
    # until HMAC verification passes below.
    try:
        token_id = await asyncio.to_thread(_verify_hook_token, request)
    except webhooks.WebhookStoreUnreadable:
        # Verification reads the token store, so a malformed store raises here
        # too. Answer with the same neutral 503 the kill-switch read uses: an
        # outside caller must not learn the operator's store needs repair, and
        # the alternative is an unhandled 500. Not recorded to the run store —
        # that may be the unreadable file.
        _sel().log_api_access(
            caller=request.remote or "unknown",
            operation=operation,
            outcome="denied",
            source="webhook",
            error="webhook store unreadable",
        )
        webhooks.count_request(webhooks.METRIC_OUTCOME_UNAVAILABLE)
        return web.json_response(
            {"error": "inbound webhooks are unavailable", "code": "webhooks_unavailable"},
            status=503,
        )
    if not token_id:
        throttled = webhooks.record_auth_failure(source)
        _sel().log_api_access(
            caller=source,
            operation=operation,
            outcome="denied",
            source="webhook",
            error="invalid token" + (" (source now throttled)" if throttled else ""),
        )
        # hook_id/token_id stay null: the caller is unidentified by definition.
        await asyncio.to_thread(
            webhooks.run_store().record,
            outcome=webhooks.OUTCOME_UNAUTHORIZED,
            name="Unknown caller",
            detail="Rejected: missing or invalid bearer token",
        )
        return web.json_response({"error": "unauthorized", "code": "unauthorized"}, status=401)

    # A source pause is an operator-owned admission decision, so enforce it
    # after the caller has authenticated but before allocating or parsing the
    # body. This is deliberately a separate store read from HMAC verification:
    # a revocation between the two checks must still fail closed there.
    source_entry: dict[str, object] | None = None
    if token_id != webhooks.LEGACY_TOKEN_ID:
        try:
            source_entry = await asyncio.to_thread(webhooks.token_store().entry_for, token_id)
        except webhooks.WebhookStoreUnreadable:
            _sel().log_api_access(
                caller=source,
                operation=operation,
                outcome="denied",
                source="webhook",
                resources=f"token:{token_id}",
                error="webhook store unreadable",
            )
            webhooks.count_request(webhooks.METRIC_OUTCOME_UNAVAILABLE)
            return web.json_response(
                {"error": "inbound webhooks are unavailable", "code": "webhooks_unavailable"},
                status=503,
            )
        if source_entry is None:
            # Revoked after bearer lookup: do not read the caller's body and do
            # not let the vanished row silently become a legacy-style source.
            _sel().log_api_access(
                caller=source,
                operation=operation,
                outcome="denied",
                source="webhook",
                resources=f"token:{token_id}",
                error="webhook source revoked during admission",
            )
            # A credential this build judged and refused, so it shares the
            # recorded member rather than minting a second auth label.
            webhooks.count_request(webhooks.OUTCOME_UNAUTHORIZED)
            return web.json_response({"error": "unauthorized", "code": "unauthorized"}, status=401)
        if source_entry.get("enabled", True) is False:
            _sel().log_api_access(
                caller=source,
                operation=operation,
                outcome="denied",
                source="webhook",
                resources=f"token:{token_id}",
                error="webhook source paused by operator",
            )
            await asyncio.to_thread(
                webhooks.run_store().record,
                outcome=webhooks.OUTCOME_DISABLED,
                name=str(source_entry.get("label") or "Paused source"),
                token_id=token_id,
                detail="Webhook source is paused in the dashboard",
            )
            return web.json_response(
                {"error": "webhook source is paused", "code": "source_disabled"},
                status=503,
            )

    async def log_refusal(code: str, detail: str) -> None:
        await log_refused_call(
            source=source,
            operation=operation,
            token_id=token_id,
            entry=source_entry,
            code=code,
            detail=detail,
        )

    if source_entry is None or webhooks.webhook_target(source_entry) is None:
        if bound:
            await log_refusal("token_has_no_target", "")
            webhooks.count_request(webhooks.METRIC_OUTCOME_REJECTED_BODY)
            return web.json_response(
                {
                    "error": "this token starts agent runs: use POST /api/hooks/agent",
                    "code": "token_has_no_target",
                },
                status=403,
            )
    elif not bound:
        # A token bound to one place may not start a run of its own choosing.
        await log_refusal(
            "token_has_a_target", "Sent to /api/hooks/agent: this token works on /api/hooks/send"
        )
        webhooks.count_request(webhooks.METRIC_OUTCOME_REJECTED_BODY)
        return web.json_response(
            {
                "error": "this token sends to one chat or Bot: use POST /api/hooks/send",
                "code": "token_has_a_target",
            },
            status=403,
        )

    # Read the RAW body before anything parses it: the signature covers the exact
    # bytes the caller signed, and re-serialising a parsed dict can never
    # reproduce them (key order, separators and unicode escaping all differ).
    # The endpoint-local streaming reader caps both fixed-length and chunked
    # bodies far below the app-wide 60 MiB artifact-upload allowance.
    try:
        raw_body = await _read_hook_body(request)
    except _HookBodyTooLarge:
        await log_refusal("body_too_large", f"Request body exceeds {_HOOK_BODY_MAX_BYTES} bytes")
        webhooks.count_request(webhooks.METRIC_OUTCOME_REJECTED_BODY)
        return web.json_response(
            {
                "error": f"request body exceeds {_HOOK_BODY_MAX_BYTES} bytes",
                "code": "body_too_large",
            },
            status=413,
        )
    except Exception:
        await log_refusal("body_unreadable", "Could not read the request body")
        webhooks.count_request(webhooks.METRIC_OUTCOME_REJECTED_BODY)
        return web.json_response(
            {"error": "could not read request body", "code": "body_unreadable"}, status=400
        )

    # A valid bearer proves who; the signature proves the body and defeats
    # replay. Failures feed the SAME per-source throttle as a bad bearer — a
    # signature-guessing flood is the same abuse shape as a token-guessing one.
    sig_error, signature = await asyncio.to_thread(
        _verify_hook_signature, request, token_id, raw_body
    )
    if sig_error:
        throttled = webhooks.record_auth_failure(source)
        _sel().log_api_access(
            caller=source,
            operation=operation,
            outcome="denied",
            source="webhook",
            error=sig_error + (" (source now throttled)" if throttled else ""),
        )
        await asyncio.to_thread(
            webhooks.run_store().record,
            outcome=webhooks.OUTCOME_UNAUTHORIZED,
            name="Unsigned caller",
            token_id=token_id,
            detail=f"Rejected: {sig_error}",
        )
        return web.json_response({"error": sig_error, "code": "signature_rejected"}, status=401)

    # Replay insertion occurs inside verify_signature, so only a fully valid
    # request reaches this successful-use stamp. Failed/missing signatures must
    # never make a credential look recently used in the dashboard.
    if token_id != webhooks.LEGACY_TOKEN_ID:
        try:
            await asyncio.to_thread(webhooks.token_store().stamp_used, token_id)
        except (OSError, webhooks.WebhookStoreUnreadable):
            # The stamp is bookkeeping; a caller already past HMAC must not be
            # rejected because it could not be written. The unreadable case is
            # narrow (the kill-switch read above reads the same file and would
            # have answered 503), but it is reachable if the file is replaced
            # between the two reads.
            logger.warning("webhook credential last_used_at stamp failed", exc_info=True)
    webhooks.record_auth_success(source)
    mark = webhooks.cut_mark(off_at, cuts.get(token_id))
    return AdmittedCall(source, token_id, source_entry, raw_body, mark, admitted_at, signature)
