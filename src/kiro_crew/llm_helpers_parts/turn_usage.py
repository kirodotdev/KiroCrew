"""What a turn cost, which backend served it, and the per-interaction telemetry event.

Served through :mod:`kiro_crew.llm_helpers`, which callers and tests import and
patch; this module never imports it.
"""

from __future__ import annotations

import logging
import sys
from typing import Any, TypeGuard

from kiro_crew.agent_sdk.drivers.acp_turn_vocab import (
    TurnUsage,
    merge_request_ids,
    resolve_billing_stats,
)
from kiro_crew.credit_math import add_credits

logger = logging.getLogger("kiro_crew.llm_helpers")


# Runaway guard for the billing-stats wrapper walk, NOT a depth limit: a real
# provider stack ends long before it. It stops a source that synthesizes
# attributes (a ``MagicMock`` answers every ``getattr``). ``wrapper_chain``
# walks the same graph with the same guard.
_WRAPPER_WALK_MAX_NODES = 64

# Holder attributes the billing-stats walk follows, in order.
_BILLING_STAT_HOLDERS: tuple[str, ...] = ("_client", "_handle", "_sess", "provider")

# "No prior stats object was observed", distinct from a provider that exposes None.
_NO_PRIOR_STATS = object()

# Where stream_and_collect publishes the billing summed over ALL attempts of one
# turn. A retry installs fresh stats, so reading last_prompt_stats afterwards
# would drop an attempt billed before a transient error. The value is a
# (stats object, TurnUsage) pair: the provider outlives the turn, and the stats
# identity tells a later turn the sum is not its own.
_TURN_BILLED_ATTR = "_kc_turn_billed"
# Where stream_and_collect keeps the same pair for the attempts the turn in flight has
# finished so far, rewritten as each one ends, retried and continued ones included. It is
# never consumed: a reader during the turn (a pooled task's credit cap) tells it apart
# from an earlier turn's by comparing it with what the provider held before the turn.
_TURN_BILLED_SO_FAR_ATTR = "_kc_turn_billed_so_far"


def record_interaction_event(
    client: object, session_key: str, surface: str, *, usage: TurnUsage | None = None
) -> None:
    """Record one per-interaction telemetry event via the PlatformContext seam.

    *client* is read by reflection only, so a channel engine may pass the
    provider slot it holds (``object | None`` until the session is claimed).
    *usage* is the turn's usage when the caller already read it (a consuming
    read leaves only the last attempt's stats behind); otherwise it is read
    from *client* without consuming anything.

    The payload is metadata only (session key, surface, model, and on a KAS
    turn the backend request ids and the turn's credits; see
    :func:`_interaction_request_fields`), never prompt, response or file text.
    Best-effort: a telemetry failure never affects the turn. Shared by every
    surface so the payload shape cannot drift.
    """
    from kiro_crew.platform import current_context

    try:
        # After Kiro startup the model is the inner client's ``model`` property;
        # before startup it is ``_model``. Try both, inner client first.
        inner = getattr(client, "_client", client)
        model = ""
        for obj in (inner, client):
            model = getattr(obj, "model", "") or getattr(obj, "_model", "") or ""
            if model:
                break
        data: dict[str, Any] = {"session_key": session_key, "surface": surface, "model": model}
        data.update(_interaction_request_fields(client, usage))
        current_context().telemetry.record_event("interaction", data)
    except Exception:
        logger.debug("telemetry.record_event(interaction) failed", exc_info=True)


def _interaction_request_fields(client: object, usage: TurnUsage | None) -> dict[str, Any]:
    """``request_ids`` and ``credits`` for the interaction event, or ``{}``.

    Read the way billing is read (:func:`provider_last_turn_usage`) but with
    ``consume=False``, so the usage row that persists the turn still finds its
    total. Only a turn whose usage names backend request ids (or dropped some)
    gets the fields: only KAS lists them, so every other backend's event keeps
    its old shape. ``request_ids_dropped`` appears only when ids were left out.
    Never raises.
    """
    try:
        if not isinstance(usage, TurnUsage):
            usage = provider_last_turn_usage(client, consume=False)
        request_ids, cut = merge_request_ids(getattr(usage, "request_ids", ()), ())
        dropped = int(getattr(usage, "request_ids_dropped", 0) or 0) + cut
        if not request_ids and not dropped:
            return {}
        fields: dict[str, Any] = {
            "request_ids": list(request_ids),
            "credits": float(usage.credits or 0.0),
        }
        if dropped:
            fields["request_ids_dropped"] = dropped
        return fields
    except Exception:
        logger.debug("interaction request ids read failed", exc_info=True)
        return {}


def _billing_stats(provider: Any) -> Any:
    """The per-turn stats object behind *provider*, or ``None``.

    Returned as the object so callers can compare identity: the runner installs
    a FRESH stats object as a turn begins. Each holder is read through
    :func:`resolve_billing_stats`. A holder whose read fails is skipped, so a
    faulty wrapper cannot lose billing a later node still carries.
    """
    try:
        holders = _billing_stat_holders(provider)
    except Exception:
        logger.debug("billing stats holder walk failed", exc_info=True)
        return None
    for node in holders:
        try:
            stats = resolve_billing_stats(node)
        except Exception:
            logger.debug("billing stats read failed for one holder", exc_info=True)
            continue
        if stats is not None:
            return stats
    return None


def _attempt_usage(provider: Any, *, since: Any = _NO_PRIOR_STATS) -> TurnUsage:
    """Billing accrued on ONE attempt, read from the provider's live stats.

    ``since`` is the stats object seen before the attempt. A dispatch that fails
    before the runner installs fresh stats leaves the PREVIOUS turn's object in
    place; the identity check then reports nothing instead of billing it twice.
    """
    stats = _billing_stats(provider)
    if stats is None:
        return TurnUsage()
    if since is not _NO_PRIOR_STATS and stats is since:
        return TurnUsage()
    try:
        # Prefer the stats object's own converter: it carries every billing
        # dimension (claude: tokens, cache, cost_usd; kiro: credits). Without one,
        # or if it fails, fall back to credits so a billed turn is not zeroed.
        to_usage = getattr(stats, "to_turn_usage", None)
        if callable(to_usage):
            try:
                usage = to_usage()
            except Exception:
                logger.debug("to_turn_usage failed; falling back to credits", exc_info=True)
                usage = None
            if isinstance(usage, TurnUsage):
                return usage
        return TurnUsage(credits=float(getattr(stats, "credits", 0.0) or 0.0))
    except Exception:
        logger.debug("attempt usage read failed", exc_info=True)
    return TurnUsage()


def usage_has_billing(usage: TurnUsage) -> bool:
    """True when *usage* carries any billing dimension worth a row.

    The one predicate behind every persist gate, so a new billing dimension
    (like claude's ``cost_usd``) is not dropped by a stale copy.
    """
    return bool(
        usage.credits
        or usage.cost_usd
        or usage.input_tokens
        or usage.output_tokens
        or usage.cache_creation_tokens
        or usage.cache_read_tokens
    )


_TOKEN_KEYS: tuple[str, ...] = ("input_tokens", "output_tokens", "total_tokens")
# The engine's own counts that make the Usage's two: the input count includes the
# prompt tokens read from or written to the engine's cache.
_ENGINE_COUNTS: tuple[str, ...] = (
    "input_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "output_tokens",
)


def _is_count(value: Any) -> TypeGuard[int]:
    """A token count: an int that is not a bool, and not negative."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def good_amount(value: Any) -> TypeGuard[int | float]:
    """An amount (credits, a dollar cost): int or float, not a bool, finite, above 0."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        # Not math.isfinite, which raises on an int too large for a float.
        and 0 < value <= sys.float_info.max
    )


def good_usage(usage: Any) -> dict[str, int | float] | None:
    """The good items of an untrusted Crew API ``Usage`` mapping; ``None`` when none is.

    The one rule every place that answers, keeps or reads a ``Usage`` applies. It has
    two items, and a bad one is dropped on its own. The token counts are one item, as
    the total is their sum: all three ints (not bools), none negative, ``total_tokens``
    equal to ``input_tokens + output_tokens`` and above 0. ``credits``: an int or float
    (not a bool), finite and above 0. Any other key is dropped. Never raises.
    """
    if not isinstance(usage, dict):
        return None
    good: dict[str, int | float] = {}
    tokens_in, tokens_out, total = (usage.get(name) for name in _TOKEN_KEYS)
    if (
        _is_count(tokens_in)
        and _is_count(tokens_out)
        and _is_count(total)
        and total == tokens_in + tokens_out
        and total > 0
    ):
        good.update(input_tokens=tokens_in, output_tokens=tokens_out, total_tokens=total)
    credits = usage.get("credits")
    if good_amount(credits):
        good["credits"] = credits
    return good or None


def crew_api_usage(usage: Any) -> dict[str, int | float] | None:
    """The Crew API ``Usage`` object for a ``TurnUsage``, by :func:`good_usage`.

    The engine's fields are taken as they are, never converted, so a bool or a fraction
    stays bad; a missing or ``None`` field counts as 0. When any of the four counts in
    :data:`_ENGINE_COUNTS` is not a non-negative int, the token item is bad. Never raises.
    """
    try:
        raw = [getattr(usage, name, None) for name in _ENGINE_COUNTS]
        credits = getattr(usage, "credits", None)
    except Exception:
        logger.debug("turn usage read failed", exc_info=True)
        return None
    counts = [0 if value is None else value for value in raw]
    shaped: dict[str, Any] = {"credits": credits}
    if all(_is_count(value) for value in counts):
        tokens_in, tokens_out = sum(counts[:3]), counts[3]
        shaped.update(
            input_tokens=tokens_in, output_tokens=tokens_out, total_tokens=tokens_in + tokens_out
        )
    return good_usage(shaped)


def _sum_usage(left: TurnUsage, right: TurnUsage) -> TurnUsage:
    """Add two attempts' billing. Never raises; unknown fields stay at zero.

    Credits are added in decimal (:func:`add_credits`), so attempts of 0.7 and 0.1 bill
    0.8, and a sum past float range keeps the left side's credits.
    """
    try:
        request_ids, cut = merge_request_ids(
            getattr(left, "request_ids", ()), getattr(right, "request_ids", ())
        )
        return TurnUsage(
            credits=add_credits(float(left.credits or 0.0), float(right.credits or 0.0)),
            input_tokens=int(getattr(left, "input_tokens", 0) or 0)
            + int(getattr(right, "input_tokens", 0) or 0),
            output_tokens=int(getattr(left, "output_tokens", 0) or 0)
            + int(getattr(right, "output_tokens", 0) or 0),
            cache_creation_tokens=int(getattr(left, "cache_creation_tokens", 0) or 0)
            + int(getattr(right, "cache_creation_tokens", 0) or 0),
            cache_read_tokens=int(getattr(left, "cache_read_tokens", 0) or 0)
            + int(getattr(right, "cache_read_tokens", 0) or 0),
            cost_usd=float(getattr(left, "cost_usd", 0.0) or 0.0)
            + float(getattr(right, "cost_usd", 0.0) or 0.0),
            num_turns=int(getattr(left, "num_turns", 0) or 0)
            + int(getattr(right, "num_turns", 0) or 0),
            context_sum_tokens=int(getattr(left, "context_sum_tokens", 0) or 0)
            + int(getattr(right, "context_sum_tokens", 0) or 0),
            request_ids=request_ids,
            request_ids_dropped=int(getattr(left, "request_ids_dropped", 0) or 0)
            + int(getattr(right, "request_ids_dropped", 0) or 0)
            + cut,
            unbilled_answers=int(getattr(left, "unbilled_answers", 0) or 0)
            + int(getattr(right, "unbilled_answers", 0) or 0),
        )
    except Exception:
        logger.debug("usage sum failed", exc_info=True)
        return left


def provider_last_turn_usage(
    provider: Any, *, since: Any = _NO_PRIOR_STATS, consume: bool = True
) -> TurnUsage:
    """Best-effort read of the just-completed turn's billing usage.

    ``stream_and_collect`` returns only text, so background surfaces (cron,
    heartbeat, autonudge, workflow, task-runner self-review) have no event for
    :func:`persist_token_record_async`. This rebuilds the turn's ``TurnUsage``.

    A turn can span several attempts, each with fresh stats, so the total
    ``stream_and_collect`` published is preferred and consumed here (reported
    once). ``consume=False`` reads it without clearing. Callers that drive
    ``provider.stream`` themselves publish no total and get the live read,
    guarded by ``since`` (see :func:`_attempt_usage`).

    The total is accepted only while its stats object is still the provider's
    current one. The provider outlives the turn, so a total left unread would
    otherwise bill one turn's spend to the next. Never raises; a provider with
    no stats yields an empty ``TurnUsage``.
    """
    try:
        accumulated = getattr(provider, _TURN_BILLED_ATTR, None)
        if isinstance(accumulated, tuple) and len(accumulated) == 2:
            published_stats, total = accumulated
            # Clear on every consuming read, match or not, so a stale total is
            # never seen by a third turn.
            if consume:
                try:
                    delattr(provider, _TURN_BILLED_ATTR)
                except Exception:
                    logger.debug("clearing accumulated turn usage failed", exc_info=True)
            if isinstance(total, TurnUsage) and published_stats is _billing_stats(provider):
                return total
    except Exception:
        logger.debug("accumulated turn usage read failed", exc_info=True)
    return _attempt_usage(provider, since=since)


def turn_usage_so_far(provider: Any, *, published_before: Any, stats_before: Any) -> TurnUsage:
    """What the turn in flight on *provider* has been billed so far. Never raises.

    The attempts it has finished, as ``stream_and_collect`` publishes them
    (:data:`_TURN_BILLED_SO_FAR_ATTR`), plus the live attempt's billing unless its stats
    object is still the one the last finished attempt left (a retry or continuation that
    has not installed fresh stats yet), which is the reading the stream folds each
    attempt with. *published_before* and *stats_before* are what the provider held before
    the turn began, so neither an earlier turn's sum nor its stats count.
    """
    finished, counted = TurnUsage(), stats_before
    try:
        published = getattr(provider, _TURN_BILLED_SO_FAR_ATTR, None)
        if (
            published is not published_before
            and isinstance(published, tuple)
            and len(published) == 2
            and isinstance(published[1], TurnUsage)
        ):
            counted, finished = published
    except Exception:
        logger.debug("the turn's running usage could not be read", exc_info=True)
    return _sum_usage(finished, _attempt_usage(provider, since=counted))


def _billing_stat_holders(provider: Any) -> "list[Any]":
    """Objects that may carry ``last_prompt_stats``, nearest wrapper first.

    Each seam keeps the turn-runner behind a different attribute (``_client``,
    ``_handle``, ``_sess.provider``), so all are walked; otherwise a claude_code
    or bedrock background turn reports 0 credits. The walk is depth-first and
    identity-deduped: a self-referential chain cannot loop, and the stats at the
    bottom of a deep stack are reached before the node budget runs out.

    A seam missing from :data:`_BILLING_STAT_HOLDERS` goes unbilled, which is why
    the billing read prefers :meth:`LLMProvider.billing_stats`.
    """
    out: list[Any] = []
    seen: set[int] = set()
    # A stack: push children in reverse so they come off in holder order.
    frontier: list[Any] = [provider]
    while frontier and len(out) < _WRAPPER_WALK_MAX_NODES:
        node = frontier.pop()
        if node is None or id(node) in seen:
            continue
        seen.add(id(node))
        out.append(node)
        for attr in reversed(_BILLING_STAT_HOLDERS):
            frontier.append(getattr(node, attr, None))
    return out


def _provider_label(provider: Any) -> str:
    """Backend label for the usage row's ``provider`` dimension. Never raises.

    An empty label drops the row out of the usage page's provider breakdowns.
    ``provider_label`` answers from the backend that served the turn; reading
    ``config.agent.provider`` would always say ``acp``. The wrapper chain is
    walked because a wrapped provider is not recognised directly; the first
    non-default label wins, else the default.
    """
    try:
        from kiro_crew.agent_sdk.drivers.acp import provider_label
        from kiro_crew.agent_sdk.drivers.acp_turn_vocab import PROVIDER_LABEL_DEFAULT

        for node in _billing_stat_holders(provider):
            label = provider_label(node)
            if label and label != PROVIDER_LABEL_DEFAULT:
                return label
        return PROVIDER_LABEL_DEFAULT
    except Exception:
        logger.debug("resolving provider label failed", exc_info=True)
        return ""
