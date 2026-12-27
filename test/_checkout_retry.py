"""The retry twin that follows every blobless or sparse checkout step.

actions/checkout retries its fetch but not its checkout phase, where a blobless
or sparse clone fetches blobs on demand. Each such step therefore runs with
``continue-on-error: true`` and is followed by a copy gated on its failure.
A test that pins a job's exact steps calls :func:`without_retries`, which checks
each twin mirrors the step before it and drops it, so the pin still holds on the
job's real shape and a twin cannot carry anything its original does not.
"""

from __future__ import annotations

import re

RETRY_STEP_NAME = "Retry the checkout after a failed attempt"

#: The only keys a twin may differ on from its original.
_OWN_KEYS = frozenset({"id", "name", "if", "continue-on-error"})


def _squeezed(expression: str) -> str:
    return re.sub(r"\s+", "", expression)


def is_lazy_checkout(step: dict) -> bool:
    """A checkout step whose checkout phase fetches blobs on demand."""
    if not str(step.get("uses", "")).startswith("actions/checkout@"):
        return False
    options = step.get("with") or {}
    return options.get("filter") == "blob:none" or "sparse-checkout" in options


def is_retry(step: dict) -> bool:
    return step.get("name") == RETRY_STEP_NAME


def check_twin(original: dict, twin: dict) -> None:
    """Fail unless ``twin`` is ``original`` re-run on that step's failure only."""
    assert is_lazy_checkout(original), f"a retry follows a non-lazy step: {original}"
    step_id = original.get("id")
    assert step_id and re.fullmatch(r"checkout(-\d+)?", step_id), original
    assert original.get("continue-on-error") is True, original
    # The twin keeps its original's guard, so it never runs where the original could not.
    gate = f"steps.{step_id}.outcome == 'failure'"
    expected = f"{gate} && ({original['if']})" if "if" in original else gate
    assert _squeezed(twin.get("if", "")) == _squeezed(expected), (original, twin)
    assert "continue-on-error" not in twin and "id" not in twin, twin
    strip = {k: v for k, v in original.items() if k not in _OWN_KEYS}
    assert {k: v for k, v in twin.items() if k not in _OWN_KEYS} == strip, (original, twin)


def without_retries(steps: list[dict]) -> list[dict]:
    """``steps`` with each checked retry twin removed."""
    kept: list[dict] = []
    for step in steps:
        if is_retry(step):
            assert kept, "a retry twin opens the job"
            check_twin(kept[-1], step)
            continue
        kept.append(step)
    return kept
