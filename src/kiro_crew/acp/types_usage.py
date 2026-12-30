"""Why a turn was refused and what it cost: the records a completed turn carries."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class RefusalInfo:
    """Why the model declined a turn -- one shape for every harness.

    A refusal is DETERMINISTIC (the same prompt hits the same filter), so the
    thing a user needs is not a retry but the reason. Harnesses report that
    reason very unevenly: the Kiro service sends a category, a canned
    explanation and sometimes a model that would accept the request
    (``ACP_BACKENDS_STRUCTURED_REFUSAL``); Anthropic's adapter sends the word
    ``refusal`` and nothing else; a harness not yet written will send something
    in between. Rather than a card per harness, every harness fills whatever
    fields it has and leaves the rest EMPTY -- never a guessed value -- and the
    single refusal card renders a line per non-empty field.

    Every field is provider text bound for the dashboard: producers redact all
    of them before they land here. A harness that reports no reason at all
    (Anthropic's bare ``refusal`` stop reason) produces no instance -- the
    stop reason alone drives the dashboard branch.
    """

    #: Provider's refusal class in its own spelling (``CYBER``). Empty = unknown.
    category: str = ""
    #: Provider's own words, already redacted. Empty = none given.
    explanation: str = ""
    #: A model the provider says would take the request. Empty = none named.
    recommended_model: str = ""


@dataclass
class TurnUsage:
    """Per-turn usage/billing for one completed agent turn.

    Carried on AcpEvent (EVENT_COMPLETE). Each provider fills the dimensions it
    bills in and leaves the rest at 0: claude_code/bedrock fill token counts +
    cost_usd, kiro (acp) fills credits. Consumers read whichever is non-zero.

    ``num_turns`` is the number of model calls the turn made and
    ``context_sum_tokens`` the context-window occupancy reported after each of
    them, added up: the volume of context the turn's calls carried. kiro-cli
    fills both from its per-call ``_kiro.dev/metadata`` frames (see
    ``AcpPromptStats.note_metadata_frame``); they are not billed token counts.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    credits: float = 0.0
    num_turns: int = 0
    duration_ms: int = 0
    context_sum_tokens: int = 0
    #: The backend's own id for each model request the turn made, in the order
    #: the engine listed them. Only KAS sends them (``kas_wire.turn_request_ids``);
    #: every other backend leaves the tuple empty. Metadata, not billing.
    request_ids: tuple[str, ...] = ()
    #: Entries the engine listed that ``request_ids`` does not carry (malformed,
    #: or past ``MAX_TURN_REQUEST_IDS``), so a cut list reads as cut.
    request_ids_dropped: int = 0
    #: Prompt answers the turn took that gave no token counts
    #: (``claude_queued_steer``): with one, the counts above are not the whole turn's.
    unbilled_answers: int = 0


#: Bounds on the request ids one turn carries (``kas_wire.turn_request_ids``).
MAX_TURN_REQUEST_IDS = 256


def merge_request_ids(left: object, right: object) -> tuple[tuple[str, ...], int]:
    """*left*'s request ids, then *right*'s new ones, capped, and how many the cap cut.

    The union two attempts of one turn report: each attempt's frame lists only
    the requests it made, and a frame replayed into a later attempt repeats ids
    already counted. A side that is not a tuple of strings adds nothing. The
    count is the distinct ids left out at ``MAX_TURN_REQUEST_IDS``. Never raises.
    """
    out: list[str] = []
    cut: set[str] = set()
    for side in (left, right):
        if not isinstance(side, tuple):
            continue
        for rid in side:
            if not isinstance(rid, str) or rid in out:
                continue
            if len(out) < MAX_TURN_REQUEST_IDS:
                out.append(rid)
            else:
                cut.add(rid)
    return tuple(out), len(cut)
