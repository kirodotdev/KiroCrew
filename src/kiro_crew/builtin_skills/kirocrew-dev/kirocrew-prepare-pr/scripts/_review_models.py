"""Which model each local review lane runs on, for ``local_review.py``.

A review subagent spawned on a model the account is not served runs on the
account's default instead, and its verdict is then read as the pinned model's.
So each pinned lane is placed on a model the account is served: its pin, else the
first served model in its ``model_tier``, else the model an operator names for it
with ``--lane-model``. A lane with none of these is refused. Each lane is placed on
its own, so one refused lane never stops another lane's brief.

Stdlib only; Python 3.10+ (the package floor), like its sibling scripts.
"""

from typing import Any, Optional

#: ``assemble``'s default: the pins are not checked against any served list.
SERVED_NOT_CHECKED = object()

#: ``assemble``'s ``served`` when the dispatch cannot pin a model (an engine
#: sub-agent): every lane runs on the dispatching chat's own model.
MODEL_INHERITED = object()


class UnservedModel(EnvironmentError):
    """Neither a reviewer's pin nor any model in its tier is served to this account."""


def in_tier(model: str, tier: str) -> bool:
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
    match = next((m for m in served if tier and in_tier(m, tier)), None)
    if match is None:
        raise UnservedModel(
            "the {} reviewer pins {!r} (tier {!r}), and this account is served neither "
            "it nor any model in that tier. Served: {}. To run this lane on a weaker "
            "served model, pass --lane-model {}=MODEL.".format(
                name, pin, tier, ", ".join(served) or "none", name
            )
        )
    return match, [
        "MODEL FALLBACK: {!r} is not served to this account, so this lane runs on {!r} "
        "from tier {!r}. Local green is weaker than server green.".format(pin, match, tier)
    ]


def parse_lane_models(values: list[str]) -> dict[str, str]:
    """The ``--lane-model NAME=MODEL`` values as one model per lane. Raises ValueError."""
    lane_models: dict[str, str] = {}
    for value in values:
        name, sep, model = (part.strip() for part in value.partition("="))
        if not (sep and name and model):
            raise ValueError("--lane-model takes NAME=MODEL, not {!r}".format(value))
        if name in lane_models:
            raise ValueError("--lane-model names the {} lane more than once".format(name))
        lane_models[name] = model
    return lane_models


def resolve_lane_override(
    name: str,
    model: str,
    pin: str,
    tier: Optional[str],
    ci_model: str,
    served: Optional[list[str]],
) -> list[str]:
    """The notes for lane *name* run on *model*, the operator's choice. Raises UnservedModel.

    An operator names a model for a lane whose pin and tier are not served, so the
    lane runs a weaker model than CI's lane does, and its brief says so. A *model*
    the account is not served is refused like an unserved pin: spawned, it would
    run on the account's default.
    """
    if served is not None and model not in served:
        raise UnservedModel(
            "the {} lane's --lane-model {!r} is not served to this account either. "
            "Served: {}.".format(name, model, ", ".join(served) or "none")
        )
    notes = [
        "MODEL OVERRIDE: by the operator's --lane-model {}={}, this lane runs on {!r}, a "
        "weaker model than CI's lane runs ({!r}; the profile pins {!r}, tier {!r}). Local "
        "green is weaker than server green.".format(name, model, model, ci_model, pin, tier)
    ]
    if served is None:
        notes.append(
            "SERVED MODEL UNVERIFIED: the account's model list could not be read, so "
            "{!r} is passed on unchecked. Check the run's served model before reading "
            "its verdict as that model's.".format(model)
        )
    return notes


def place_lane(lane: Any, tier: Optional[str], served: Any, override: Optional[str] = None) -> Any:
    """*lane* moved onto the model it runs on here. Raises :class:`UnservedModel`.

    *served* is the account's served model ids, ``None`` when they could not be
    read, or :data:`MODEL_INHERITED`. *override* is the operator's ``--lane-model``
    choice; one equal to the pin is just the pin. The profile-against-CI drift note
    stays as it was: a fallback's or an override's own note already says the lane
    runs on a model other than the pin.
    """
    if served is MODEL_INHERITED:
        note = (
            "MODEL INHERITED: this lane runs on the dispatching chat's own model, not "
            "{!r}. Local green is weaker than server green.".format(lane.profile_model)
        )
        return lane._replace(notes=lane.notes + [note], model_inherited=True)
    if override is not None and override != lane.profile_model:
        notes = resolve_lane_override(
            lane.name, override, lane.profile_model, tier, lane.ci_model, served
        )
        return lane._replace(
            local_model=override,
            notes=lane.notes + notes,
            served_checked=served is not None,
            model_override=True,
        )
    model, notes = resolve_served_model(lane.name, lane.profile_model, tier, served)
    return lane._replace(
        local_model=model,
        notes=lane.notes + notes,
        # Unverified (no listing) keeps the brief's instruction to drop to the tier.
        served_checked=served is not None,
    )
