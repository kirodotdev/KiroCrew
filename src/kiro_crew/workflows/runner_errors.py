"""The bounded, redacted failure texts a workflow run records: an agent call's error, a
run's own error, the ceiling error and an unlabeled call's display label.

``kiro_crew.workflows.runner`` imports every name here and stays the import path.
"""

from __future__ import annotations

# Optional dependency (gate F1, same rationale as ``_sel``): credential / exfil
# redaction lives in the app layer. Applied to captured agent-failure text before
# it is persisted, because a transport-level error can echo back a URL carrying a
# token. Absent (standalone engine) → the text is stored as-is, still truncated.
try:
    from kiro_crew.security import redact_credentials as _redact_credentials
    from kiro_crew.security import redact_exfiltration_urls as _redact_exfil
except ImportError:  # pragma: no cover - security is app-layer optional
    _redact_credentials = None  # type: ignore[assignment]
    _redact_exfil = None  # type: ignore[assignment]

# Cap on a persisted per-agent failure description: enough to identify the fault,
# short enough that a wide fan-out of failures can't bloat the run record.
MAX_AGENT_ERROR_CHARS = 500

# Cap on a run's own failure text (a script's exception, an authoring failure):
# it is stored on the run, listed with it and sent back into the chat.
MAX_RUN_ERROR_CHARS = 2000

# Bounds on the ceiling error text (see ``_ceiling_error_text``). A run can fan
# out over many agent calls with script-supplied (unbounded) labels; name only
# the first few, truncate each label, and backstop the whole text at
# ``MAX_AGENT_ERROR_CHARS`` so the stored/injected error can't bloat the record.
CEILING_MAX_NAMED_AGENTS = 5
CEILING_MAX_LABEL_CHARS = 60


def _redact_then_cut(text: str, limit: int) -> str:
    """*text* with recognized secrets scrubbed, then cut to *limit* characters
    with a visible "…".

    Redact BEFORE cutting. Cutting first can slice a token in half, which
    destroys the pattern the redactors match on — and the surviving prefix is
    still real key material (see the note in security.redact_credentials about
    never emitting even a short prefix).
    """
    if _redact_exfil is not None:
        text, _ = _redact_exfil(text)
    if _redact_credentials is not None:
        text, _ = _redact_credentials(text)
    if len(text) > limit:
        text = text[:limit] + "…"
    return text


def describe_agent_error(exc: BaseException) -> str:
    """Bounded, redacted one-liner explaining why an agent call failed.

    Recording only ``ok=False`` makes a post-mortem impossible — you cannot tell
    a throttle from a bad prompt from a crashed backend. Type + message is the
    smallest thing that answers that.

    No traceback on purpose: the frames add bulk without saying more than the
    type does, and they are the part most likely to carry local filesystem detail
    into a run record that is later surfaced over HTTP and into chat.

    Recognized credential formats are scrubbed here as defense in depth (the HTTP
    and chat surfaces redact again on the way out); this is not a guarantee about
    arbitrary secret-looking text.
    """
    # Redacting the whole text costs more than cutting first, but it is one
    # exception message, not a stream.
    try:
        text = f"{type(exc).__name__}: {exc}"
    except Exception:  # noqa: BLE001 - a message that cannot be printed
        text = f"{type(exc).__name__}: <unprintable>"
    return _redact_then_cut(text.strip(), MAX_AGENT_ERROR_CHARS)


def describe_run_error(exc: BaseException) -> str:
    """``repr(exc)`` redacted, then cut to ``MAX_RUN_ERROR_CHARS``.

    A script builds its own exception, so its ``repr`` can be any size, can hold
    a secret, and can raise (an int past the interpreter's digit limit, a nested
    value past the recursion limit); the type name stands in for a ``repr`` that
    raises.
    """
    try:
        text = repr(exc)
    except Exception:  # noqa: BLE001 - any repr failure gets the same stand-in
        text = f"{type(exc).__name__}(<unprintable>)"
    return _redact_then_cut(text, MAX_RUN_ERROR_CHARS)


def _fallback_label(prompt: str) -> str:
    """Display label for an unlabeled agent call: the first 40 characters of its
    prompt, taken AFTER redacting the complete prompt. Cutting first can leave a
    fragment of a secret too short for any later redactor to match. Display only;
    the prompt sent to the model is unchanged."""
    if _redact_exfil is not None:
        prompt, _ = _redact_exfil(prompt)
    if _redact_credentials is not None:
        prompt, _ = _redact_credentials(prompt)
    return prompt[:40]


def _ceiling_error_text(base: str, in_flight: list, last_event_s_ago: float) -> str:
    """Build the ceiling ``run_failed`` error text so it names the stalled
    agent(s), not just the wall-clock limit.

    Keeps the ``run exceeded {N}s`` prefix (``base``) and appends which agent
    calls were still running and how long the run had been silent, e.g.
    ``run exceeded 3600s; agent a3 "compose" still running, no event for 3540s``.
    With no call in flight (a script stuck in its own code), it reports
    ``no agent call in flight, no event for Ns`` so the two cases read apart.

    Bounded on purpose: a wide fan-out (``ctx.parallel`` over many
    ``ctx.agent`` calls with no concurrency cap) can leave hundreds of calls in
    flight, each with a script-supplied label of any length. This text is
    stored on the run record and injected into chat, so it names at most
    ``CEILING_MAX_NAMED_AGENTS`` calls ("and K more" for the rest), truncates
    each label to ``CEILING_MAX_LABEL_CHARS`` (after redacting the full label),
    and fits the whole string to ``MAX_AGENT_ERROR_CHARS`` by shrinking only the
    label section, so the silence suffix is never cut.
    """
    suffix = f", no event for {last_event_s_ago}s"
    more = ""
    if in_flight:
        shown = in_flight[:CEILING_MAX_NAMED_AGENTS]
        parts = []
        for c in shown:
            label = _redact_then_cut(str(c["label"]), CEILING_MAX_LABEL_CHARS)
            parts.append(f'agent {c["agent_id"]} "{label}" still running')
        who = "; ".join(parts)
        if len(in_flight) > len(shown):
            more = f"; and {len(in_flight) - len(shown)} more"
    else:
        who = "no agent call in flight"
    # Only the agent-label section shrinks to fit the cap; the prefix, the
    # "and K more" count and the silence suffix always stay whole.
    budget = MAX_AGENT_ERROR_CHARS - len(base) - len("; ") - len(more) - len(suffix)
    if len(who) > budget:
        who = who[: max(budget - 1, 0)] + "…"
    return f"{base}; {who}{more}{suffix}"
