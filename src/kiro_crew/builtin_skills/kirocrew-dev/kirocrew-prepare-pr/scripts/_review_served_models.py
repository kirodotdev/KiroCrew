"""Which model a local review lane runs on, from the models this account is served.

``local_review.py`` briefs each review lane on its profile pin. A subagent spawned
on a pin the account is not served runs on the account's default model instead,
and its verdict would be read as the pinned model's. This module reads the
account's served models from ``kiro-cli`` and answers, for one pin, the model the
lane runs on and the notes that say why. ``local_review.py`` applies that answer
to each lane.

Stdlib only, like its sibling scripts, and loaded by path: it imports nothing
from ``local_review.py``.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from typing import Any, Optional

#: How long the model listing may take before the pins are reported unverified.
LIST_MODELS_TIMEOUT_SECS = 60

#: ``assemble``'s default: the pins are not checked against any served list.
SERVED_NOT_CHECKED = object()

#: ``assemble``'s ``served`` when the dispatch cannot pin a model (an engine
#: sub-agent): every lane runs on the dispatching chat's own model.
MODEL_INHERITED = object()


class UnservedModel(EnvironmentError):
    """Neither a reviewer's pin nor any model in its tier is served to this account."""


def list_served_models(resolve: Callable[[list[str]], tuple[Any, Any]]) -> Optional[list[str]]:
    """The model ids ``kiro-cli`` says this account is served, in its own order.

    *resolve* is the caller's argv resolver, which answers ``(argv, refused)``.
    ``None`` when the listing cannot be read (no ``kiro-cli``, a non-zero exit, a
    timeout, a shape this does not know): the pins are then passed on unverified,
    never judged against a guess. ``auto`` is not a model, so it is left out.
    """
    argv, refused = resolve(["kiro-cli", "chat", "--list-models", "--format", "json"])
    if refused:
        return None
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=LIST_MODELS_TIMEOUT_SECS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    try:
        rows = json.loads(proc.stdout).get("models")
    except (ValueError, AttributeError):
        return None
    if not isinstance(rows, list):
        return None
    ids = [row.get("model_id") for row in rows if isinstance(row, dict)]
    return [i for i in ids if isinstance(i, str) and i and i != "auto"]


def _in_tier(model: str, tier: str) -> bool:
    """Whether *model* belongs to *tier*: ``gpt-6.x`` is every ``gpt-6.`` id, else an exact id."""
    if tier.endswith(".x"):
        return model.startswith(tier[:-1])
    return model == tier


def resolve_served_model(
    name: str, pin: str, tier: Optional[str], served: Optional[list[str]]
) -> tuple[str, list[str]]:
    """The model reviewer *name* runs on here, and the notes that say why.

    The pin when it is served; else the first served model in *tier*, in the
    listing's order, with a note naming both; with no listing, the pin, noted as
    unverified. Raises :class:`UnservedModel` when the tier has no served model
    either: a review spawned on an unserved pin would otherwise run on the
    account's default and be read as the pinned model's verdict.
    """
    if served is None:
        return pin, [
            "SERVED MODEL UNVERIFIED: the account's model list could not be read, so "
            "{!r} is passed on as pinned. Check the run's served model before reading "
            "its verdict as that model's.".format(pin)
        ]
    if pin in served:
        return pin, []
    match = next((m for m in served if tier and _in_tier(m, tier)), None)
    if match is None:
        raise UnservedModel(
            "the {} reviewer pins {!r} (tier {!r}), and this account is served neither "
            "it nor any model in that tier. Served: {}.".format(
                name, pin, tier, ", ".join(served) or "none"
            )
        )
    return match, [
        "MODEL FALLBACK: {!r} is not served to this account, so this lane runs on {!r} "
        "from tier {!r}. Local green is weaker than server green.".format(pin, match, tier)
    ]
