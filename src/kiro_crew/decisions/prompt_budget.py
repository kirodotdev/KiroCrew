"""How much text a point may send the endpoint lane, and the cut that fits it.

A point whose request length varies calls :func:`fit_prompt` before
``gate.decide``. The room is what the measured per-token cost
(``prompt_fit.token_room``) predicts answers inside the budget ``decide`` would
bound the call by. Nothing here grants anything: ``decide`` still checks consent,
scopes and the skip.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Callable

from kiro_crew.decisions import gate as _gate
from kiro_crew.decisions import prompt_fit as _prompt_fit
from kiro_crew.decisions.types import Question

logger = logging.getLogger(__name__)


def prompt_room(*, max_wait_s: float | None = None, config: Any | None = None) -> int | None:
    """The largest prompt, in :func:`prompt_size` tokens, the endpoint lane fits.

    ``None`` unless the endpoint lane is answered by a local model whose cost
    this process has measured (``prompt_fit.token_room``). The budget is the one
    ``gate.decide`` would bound the call by: ``timeout_ms``, narrowed by
    *max_wait_s*. Reads the live config and the measured samples, grants
    nothing and never raises.
    """
    try:
        cfg = config if config is not None else _gate._snapshot()
        if cfg is None:
            return None
        budget = _gate.timeout_secs(cfg, lane=_gate.LANE_ENDPOINT)
        if max_wait_s is not None and math.isfinite(max_wait_s) and max_wait_s > 0:
            budget = min(budget, max_wait_s)
        provider = getattr(_gate._decisions_config(cfg), "provider", None)
        spec = _gate._select_spec(_gate.LANE_ENDPOINT, provider)
        model = _gate.lane_model(cfg, lane=_gate.LANE_ENDPOINT)
    except Exception:
        return None
    return _prompt_fit.token_room(spec, provider, model, budget)


def rounded_wait(left: float | None, *, config: Any | None = None) -> float | None:
    if left is None or not math.isfinite(left) or left < 1:
        return left
    try:
        cfg = config if config is not None else _gate._snapshot()
        if cfg is None:
            return left
        timeout = _gate.timeout_secs(cfg, lane=_gate.LANE_ENDPOINT)
        provider = getattr(_gate._decisions_config(cfg), "provider", None)
        spec = _gate._select_spec(_gate.LANE_ENDPOINT, provider)
        if spec is None or not spec.local or left >= timeout:
            return left
        return float(math.floor(left))
    except Exception:
        return left


def prompt_size(state: dict | str, questions: list[Question]) -> int:
    """Estimated tokens of a request, in the unit :func:`prompt_room` and the skip use."""
    return _prompt_fit.prompt_tokens(next(_gate.scan_texts(state, questions)))


def fit_prompt(
    build: Callable[[int], tuple[Any, list[Question]]],
    rungs: int,
    *,
    max_wait_s: float | None = None,
    config: Any | None = None,
    room: int | None = None,
) -> tuple[Any, list[Question], int]:
    """``(state, questions, rung)``: the least trimmed request that fits :func:`prompt_room`.

    *build* returns the request at a rung, 0 untrimmed and each later rung
    smaller, up to ``rungs - 1``. With no room known, or a request that fits,
    rung 0 is returned unbuilt past it. When no rung fits, the last one is, and
    the skip in ``gate.decide`` judges it. A rung that raises ends the search on
    the last rung that built. A rung no smaller than the one kept is passed
    over, so a request no rung shortens goes as rung 0. A caller that read
    :func:`prompt_room` already passes it as *room*, so both use the same one.
    """
    state, questions = build(0)
    if room is None:
        room = prompt_room(max_wait_s=max_wait_s, config=config)
    if room is None:
        return state, questions, 0
    size = prompt_size(state, questions)
    if size <= room:
        return state, questions, 0
    rung = 0
    for step in range(1, max(1, rungs)):
        try:
            candidate, asked = build(step)
        except Exception:
            logger.debug("decisions: a trimmed request did not build", exc_info=True)
            break
        smaller = prompt_size(candidate, asked)
        if smaller >= size:
            continue
        state, questions, rung, size = candidate, asked, step, smaller
        if size <= room:
            break
    return state, questions, rung
