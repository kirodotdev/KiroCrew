"""Whether a local decision model can answer a prompt before the call's deadline.

A local model on the owner's CPU reads the prompt before it answers, so its time
grows with the prompt's length: about 10 to 12 ms per prompt token for a 2B model
in fp32 on one 8-vCPU machine, and 4.5 to 5 in bf16. A prompt long enough to
outlast ``gate.decide``'s budget would hold the server's one request slot until
the budget expires and end as a ``timeout`` row.

The cost is measured here, from this process's own calls to the local
model, so it is the cost on this machine and of the model it runs. The spec
(``docs/system-specs/modules/decisions.md``, "Prompt length on a local model")
gives the sampling rules and why.
"""

from __future__ import annotations

import math
import statistics
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from kiro_crew.decisions.consent import normalize_endpoint

#: ASCII characters to a token; every other character counts as one. The same
#: rough divisor ``skills.select`` and ``compaction.keep`` estimate with, and the
#: one ``model_route`` imports from here. It is calibrated on LATIN text, which is
#: why :func:`prompt_tokens` does not apply it to every character.
CHARS_PER_TOKEN = 4

#: Answers to prompts shorter than this are not measured: the fixed part of a
#: request (HTTP, tokenizing, the answer head) would dominate them.
MIN_SAMPLE_TOKENS = 200

#: How many recent samples a model's cost is fitted to, and how many it needs
#: before any prompt is skipped, so one slow answer decides nothing.
SAMPLES_KEPT = 9
SAMPLES_NEEDED = 3

#: The samples' longest prompt must be this many times their shortest before a
#: fixed cost is fitted apart from the cost per token.
FIT_SPREAD = 2.0

#: A prompt predicted to outlast its budget is still sent unless one at most as long
#: timed out in this long. If it answers, the old samples are dropped, so a cost
#: measured on a busy machine, or before the server was restarted faster, or only
#: from shorter prompts, is measured again.
PROBE_SECS = 60.0

MODELS_KEPT = 4

_clock: Callable[[], float] = time.monotonic
_lock = threading.Lock()
_samples: dict[tuple[str, str], deque[tuple[int, float, float]]] = {}
_timeouts: dict[tuple[str, str], deque[tuple[int, float, float]]] = {}
_in_flight: dict[str, int] = {}
_probing: set[tuple[str, str]] = set()

#: A timeout is counted only when the call's own wait reached this share of its
#: budget: an earlier ``TimeoutError`` came from the provider, not the deadline.
TIMEOUT_REACHED = 0.95


@dataclass(frozen=True)
class Call:
    """One local call that was sent: its model, its size, and whether it ran alone."""

    key: tuple[str, str]
    tokens: int
    alone: bool
    probe: bool = False

    @property
    def server(self) -> str:
        return self.key[0]


#: :func:`begin`'s answer for a prompt that is not sent.
SKIP = object()


def prompt_tokens(rendered: str) -> int:
    """Estimated tokens of *rendered*: the one 4-ASCII/1-other token rule.

    :data:`CHARS_PER_TOKEN` fits LATIN text; CJK and symbol-dense text tokenize
    denser. So only ASCII is divided and every other character counts as one
    token. ``model_route.prompt_tokens`` is this function.
    """
    raw = str(rendered or "")
    dense = sum(1 for ch in raw if ord(ch) > 127)
    return (len(raw) - dense) // CHARS_PER_TOKEN + dense


def _fit(window: Sequence[tuple[int, float, float]]) -> tuple[float, float]:
    """``(fixed_ms, ms_per_token)`` for *window*, robust to an outlying sample.

    A fixed cost is fitted only over a wide enough spread of prompt sizes, by the
    median of the pairwise slopes, and only when it comes out positive: where the
    time per token grows with length, the median rate alone already errs short,
    and a timeout corrects it.
    """
    rate = statistics.median(ms / tokens for tokens, ms, _ in window)
    sizes = [tokens for tokens, _, _ in window]
    if max(sizes) < FIT_SPREAD * min(sizes):
        return 0.0, rate
    slopes = [
        (ms_b - ms_a) / (tok_b - tok_a)
        for i, (tok_a, ms_a, _) in enumerate(window)
        for tok_b, ms_b, _ in list(window)[i + 1 :]
        if tok_b != tok_a
    ]
    slope = statistics.median(slopes)
    fixed = statistics.median(ms - slope * tokens for tokens, ms, _ in window)
    if slope <= 0 or fixed <= 0:
        return 0.0, rate
    return fixed, slope


def _predicted_ms(key: tuple[str, str], tokens: int) -> float | None:
    window = _samples.get(key)
    if window is None or len(window) < SAMPLES_NEEDED:
        return None
    fixed, per_token = _fit(window)
    return fixed + tokens * per_token


def _too_long(key: tuple[str, str], tokens: int, budget_ms: float) -> bool:
    """Whether the answers predict *tokens* at or over *budget_ms*, or enough prompts
    at most as long as it timed out under a budget no shorter."""
    predicted = _predicted_ms(key, tokens)
    if predicted is not None and (predicted >= budget_ms or math.isclose(predicted, budget_ms)):
        return True
    timed_out = _timeouts.get(key, ())
    beaten = sum(
        1 for t, b, _ in timed_out if t <= tokens and (b >= budget_ms or math.isclose(b, budget_ms))
    )
    return beaten >= SAMPLES_NEEDED


def _timed_out_lately(key: tuple[str, str], tokens: int, budget_ms: float, now: float) -> bool:
    """Whether a prompt at most *tokens* long timed out under a budget no shorter
    than *budget_ms* in the last :data:`PROBE_SECS`."""
    since = now - PROBE_SECS
    return any(
        t <= tokens and (b >= budget_ms or math.isclose(b, budget_ms)) and at > since
        for t, b, at in _timeouts.get(key, ())
    )


def begin(
    spec: Any, provider: Any, model: str, render: Callable[[], str], budget_secs: float
) -> Call | object | None:
    """Start a call to *spec*: :data:`SKIP`, a :class:`Call`, or ``None``. Never raises.

    ``None`` for any spec but the local one. :data:`SKIP` when :func:`_too_long`
    says *render*'s tokens will not answer inside *budget_secs* and a prompt no
    longer timed out under a budget no shorter in the last :data:`PROBE_SECS`;
    otherwise such a prompt goes out as a probe, one at a time per model. A call counts as alone when no other
    call to the same server is in flight, whatever its model. Every :class:`Call` must be passed to
    :func:`finish`.
    """
    try:
        if spec is None or not spec.local or not math.isfinite(budget_secs):
            return None
        key = _key(provider, model)
        tokens = prompt_tokens(render())
        with _lock:
            budget_ms = budget_secs * 1000.0
            probe = _too_long(key, tokens, budget_ms)
            if probe and (key in _probing or _timed_out_lately(key, tokens, budget_ms, _clock())):
                return SKIP
            if probe:
                _probing.add(key)
            alone = _in_flight.get(key[0], 0) == 0
            _in_flight[key[0]] = _in_flight.get(key[0], 0) + 1
        return Call(key=key, tokens=tokens, alone=alone, probe=probe)
    except Exception:
        return None


def finish(call: Call | object | None) -> None:
    """End a call :func:`begin` started."""
    if not isinstance(call, Call):
        return
    with _lock:
        if call.probe:
            _probing.discard(call.key)
        left = _in_flight.get(call.server, 0) - 1
        if left > 0:
            _in_flight[call.server] = left
        else:
            _in_flight.pop(call.server, None)


def note_answer(call: Call | object | None, ms: float | None) -> None:
    """Measure one answered call, unless it shared the server or was too short.

    A call that started while another was in flight waited for it in the server's
    queue, and that wait is not the prompt's cost. A probe that answered shows the
    old samples wrong, and the timeouts of prompts at most as long under a budget
    longer than its answer took, so they are dropped first.
    """
    if not isinstance(call, Call) or not call.alone or ms is None or ms <= 0:
        return
    with _lock:
        if call.probe:
            # Before the size check: a short probe that answered disproves the
            # timeouts as much as a long one, though it is too short to sample.
            _samples.pop(call.key, None)
            kept = [
                entry
                for entry in _timeouts.get(call.key, ())
                if entry[0] > call.tokens or entry[1] <= ms
            ]
            window = _window(_timeouts, call.key)
            window.clear()
            window.extend(kept)
        if call.tokens < MIN_SAMPLE_TOKENS:
            return
        _window(_samples, call.key).append((call.tokens, ms, _clock()))


def note_timeout(call: Call | object | None, budget_secs: float, waited_ms: float) -> None:
    """Record that a prompt this long did not answer inside this budget.

    Kept apart from the answers: a timeout says only that the cost was at least
    the budget. Only a call that ran alone, or a probe, counts, since one queued
    behind another may have spent the budget waiting, and only one whose wait
    reached the budget.
    """
    if not isinstance(call, Call) or not (call.alone or call.probe):
        return
    if not math.isfinite(budget_secs) or budget_secs <= 0:
        return
    budget_ms = budget_secs * 1000.0
    if waited_ms < TIMEOUT_REACHED * budget_ms:
        return
    with _lock:
        _window(_timeouts, call.key).append((call.tokens, budget_ms, _clock()))


#: Share of a call's budget a point plans its prompt to fill. The rest absorbs
#: the spread between a typical answer and a slow one: on the 8-vCPU machine the
#: module docstring names, a 2B model's p95 was 1.0 to 1.3 times its p50 on the
#: same prompt, and 0.75 times 1.3 stays under the budget.
ROOM_SHARE = 0.75


def _key(provider: Any, model: str) -> tuple[str, str]:
    return (normalize_endpoint(getattr(provider, "endpoint", "")), str(model or ""))


def _window(
    store: dict[tuple[str, str], deque[tuple[int, float, float]]], key: tuple[str, str]
) -> deque[tuple[int, float, float]]:
    window = store.pop(key, None)
    store[key] = window if window is not None else deque(maxlen=SAMPLES_KEPT)
    while len(store) > MODELS_KEPT:
        store.pop(next(iter(store)))
    return store[key]


def token_room(spec: Any, provider: Any, model: str, budget_secs: float) -> int | None:
    """The most tokens a prompt to *spec* is predicted to answer in, or ``None``.

    ``None`` when *spec* is not the local one or its cost is not measured yet.
    The prediction is :func:`begin`'s, held to :data:`ROOM_SHARE` of
    *budget_secs*. It is raised to :data:`MIN_SAMPLE_TOKENS` when a prompt that
    size is still predicted inside the whole budget, because a smaller request is
    never sampled and the fit could not learn that the model got faster.
    Never raises.
    """
    try:
        if spec is None or not spec.local or not math.isfinite(budget_secs) or budget_secs <= 0:
            return None
        with _lock:
            window = _samples.get(_key(provider, model))
            if window is None or len(window) < SAMPLES_NEEDED:
                return None
            fixed, per_token = _fit(window)
        if not per_token > 0:
            return None
        budget_ms = budget_secs * 1000.0
        room = max(0, int((ROOM_SHARE * budget_ms - fixed) / per_token))
        if room < MIN_SAMPLE_TOKENS and fixed + MIN_SAMPLE_TOKENS * per_token < budget_ms:
            return MIN_SAMPLE_TOKENS
        return room
    except Exception:
        return None


def typical_ms(spec: Any, provider: Any, model: str) -> float | None:
    """The median time of the measured answers from *spec*, or ``None``. Never raises."""
    try:
        if spec is None or not spec.local:
            return None
        with _lock:
            window = _samples.get(_key(provider, model))
            if window is None or len(window) < SAMPLES_NEEDED:
                return None
            return float(statistics.median(ms for _, ms, _ in window))
    except Exception:
        return None


def reset() -> None:
    """Forget every measured cost and every call in flight."""
    with _lock:
        _samples.clear()
        _timeouts.clear()
        _in_flight.clear()
        _probing.clear()
