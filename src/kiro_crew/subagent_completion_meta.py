"""Structured header facts for sub-agent completion cards.

A finished sub-agent's result is injected into the parent session as the next
turn's input (see ``gateway._subagent_done``). The dashboard renders that
injected text as a compact card instead of the machine-facing prompt it is; to
decide the outcome, tallies, and headline it needs the header FACTS — which
agent, success or failure, how much of a wave landed.

Recovering those facts by re-parsing the English header prose with regexes on the
frontend pins nothing between the two sides, so a reword of the prose here breaks
card rendering silently and with no failing test. These helpers stamp the same
facts as a structured dict on the injected message's
``meta[SUBAGENT_COMPLETION_META_KEY]`` at composition time; the frontend reads
that first and keeps the regexes only as a legacy fallback.

The dict shape mirrors ``ParsedSingleCompletion`` / ``ParsedBatchCompletion`` in
``website/src/lib/subagentCompletion.ts`` (minus ``body``, which the
frontend still derives from the message's blank-line split — a structural
boundary, not prose). Keep the two in lockstep.

Leaf module: imports only ``constants`` so any layer — the core ``subagent.py``
recovery paths and the dashboard gateway alike — can build the meta without a
dependency cycle.
"""

from __future__ import annotations

import math

# Outcome tokens shared with the frontend ``SubagentOutcome`` union. The glyph
# the prose carries is derived FROM these, not the other way round, so this is
# the single source of truth for a completion's outcome.
OUTCOME_OK = "ok"
OUTCOME_FAILED = "failed"
OUTCOME_STOPPED = "stopped"
OUTCOME_INTERRUPTED = "interrupted"


def emit_elapsed(value: object) -> float | None:
    """Elapsed seconds the meta may carry: a finite number of zero or more,
    else ``None`` and the key is omitted.

    The prose usage line (``subagent_parts.run_output``) uses this same check.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and number >= 0 else None


def emit_credits(value: object) -> float | None:
    """A credit figure the meta may carry: a finite number above zero, else
    ``None`` and the key is omitted.

    Zero also means the provider does not report credits, so it is omitted like
    an unknown figure. The wave-digest composer sums member credits through this
    same rule.
    """
    number = emit_elapsed(value)
    return number if number is not None and number > 0 else None


def emit_tokens(value: object) -> int | None:
    """A token count the meta may carry: an integer above zero, else ``None``
    and the key is omitted.

    Zero also means the harness reports no token counts (kiro-cli), so it is
    omitted like an unknown figure.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def single_completion_meta(
    *,
    agent_id: str,
    outcome: str,
    partial: bool = False,
    agent_name: str = "",
    task: str = "",
    note: str = "",
    requested_model: str = "",
    resolved_model: str = "",
    picked_model: str = "",
    backend: str = "",
    credits: float | None = None,
    elapsed: float | None = None,
    cost_usd: float | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    cached_read_tokens: int | None = None,
    cached_write_tokens: int | None = None,
    start_rejected: bool = False,
) -> dict:
    """Structured facts for a per-agent completion card.

    ``outcome`` is one of the ``OUTCOME_*`` tokens. ``note`` carries the words
    that sit beside the glyph on the restart/timeout shapes (e.g. "orphaned by
    gateway restart") — the ONLY explanation those messages carry — so the card
    can fold it into the payload without re-reading the header line. Empty on the
    ordinary completion path, where the status word is redundant with the chip.

    ``requested_model`` is the model the spawn PINNED, including an applicable
    owner-set task-kind or role pin (``"auto"`` means unpinned, deferring to the
    provider default; ``""`` means not yet populated by legacy callers);
    ``resolved_model`` is the model the session
    ACTUALLY served (``""`` ⇒ unknown/inconclusive, never a wildcard). The card
    shows the resolved model and flags a mismatch when both are known and differ
    — making a model-pinned review's real model auditable. Both
    default to ``""`` so existing callers are unchanged and the key is simply
    absent-equivalent when a provider cannot report a model.

    ``picked_model`` is the id the run's session was sent for a bare pin
    (``opus``), the side the card's downgrade check compares with; the key
    ``pickedModel`` is added only when it is known. ``backend`` is the harness the
    run executed on; the key ``backend`` is added only when it is known.

    ``credits`` and ``elapsed`` are the run's cumulative usage, unrounded: the
    values ``format_subagent_usage`` reads for the prose line. A key is added
    only when its value is known (``emit_credits`` / ``emit_elapsed``); a reader
    treats an absent key as "not reported", not as zero.

    ``cost_usd`` is the run's summed dollar cost, unrounded, under the credit
    rule. The four token counts are the run's sums over its turns, each added
    only above zero (``emit_tokens``). A credit-billed harness that reports no
    tokens (kiro-cli) therefore adds none of the five keys.

    ``partial`` marks an ``ok`` run that ended without a final reply
    (``SubagentEnding.PARTIAL``); the key is added only when it is true.

    ``start_rejected`` marks a ``stopped`` run whose start card a person rejected,
    so the card says that and not that it stopped; added only when it is true.
    """
    meta: dict = {
        "kind": "single",
        "agentId": agent_id,
        "agentName": agent_name,
        "outcome": outcome,
        "task": task,
        "note": note,
        "requestedModel": requested_model,
        "resolvedModel": resolved_model,
    }
    if picked_model:
        meta["pickedModel"] = picked_model
    if backend:
        meta["backend"] = backend
    if partial:
        meta["partial"] = True
    if start_rejected:
        meta["startRejected"] = True
    credit_value = emit_credits(credits)
    if credit_value is not None:
        meta["credits"] = credit_value
    elapsed_value = emit_elapsed(elapsed)
    if elapsed_value is not None:
        meta["elapsed"] = elapsed_value
    cost_value = emit_credits(cost_usd)
    if cost_value is not None:
        meta["costUsd"] = cost_value
    for key, tokens in (
        ("inputTokens", input_tokens),
        ("outputTokens", output_tokens),
        ("cachedReadTokens", cached_read_tokens),
        ("cachedWriteTokens", cached_write_tokens),
    ):
        token_value = emit_tokens(tokens)
        if token_value is not None:
            meta[key] = token_value
    return meta


def wave_final_meta(
    *,
    chunk: int,
    chunks: int,
    ok: int,
    failed: int,
    stopped: int,
    total: int,
    partial: int = 0,
    start_rejected: int = 0,
    credits: float | None = None,
) -> dict:
    """Structured facts for the FINAL chunk of a wave digest — the only chunk
    that carries terminal tallies. ``delivered``/``running`` are implied
    (``delivered == total``, ``running == 0``) and left for the frontend to fill,
    exactly as the regex path does.

    ``partial`` counts the completed members that ended without a final reply;
    they are not in ``ok``. The key is added only when it is above zero.
    ``start_rejected`` counts the members whose start a person rejected, under the
    same rule; they stay in ``stopped``.

    Per-member model provenance is surfaced inline in the digest
    text (``ok_lines``/``fail_lines``), which both the parent LLM and the human
    read, rather than in a structured field here — the card renders the digest
    body verbatim and no consumer reads a per-member meta list.

    ``credits`` is the sum for the members THIS chunk delivers, not the whole
    wave, so a reader adds up a wave's completion messages without counting a
    member twice. A member whose line the 60,000-character body cut drops is
    still in the sum. A digest carries no ``elapsed``.
    """
    meta: dict = {
        "kind": "batch",
        "final": True,
        "chunk": chunk,
        "chunks": chunks,
        "ok": ok,
        "failed": failed,
        "stopped": stopped,
        "total": total,
    }
    if partial:
        meta["partial"] = partial
    if start_rejected:
        meta["startRejected"] = start_rejected
    credit_value = emit_credits(credits)
    if credit_value is not None:
        meta["credits"] = credit_value
    return meta


def wave_chunk_meta(
    *,
    chunk: int,
    chunks: int,
    delivered: int,
    total: int,
    running: int,
    credits: float | None = None,
) -> dict:
    """Structured facts for a MID-wave digest chunk — progress, no tallies.

    Per-member model provenance is surfaced inline in the digest
    text, not here — see ``wave_final_meta``.

    ``credits`` is the sum for the members this chunk delivers; see
    ``wave_final_meta``. A digest carries no ``elapsed``.
    """
    meta: dict = {
        "kind": "batch",
        "final": False,
        "chunk": chunk,
        "chunks": chunks,
        "delivered": delivered,
        "total": total,
        "running": running,
    }
    credit_value = emit_credits(credits)
    if credit_value is not None:
        meta["credits"] = credit_value
    return meta
