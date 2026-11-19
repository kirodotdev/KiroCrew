"""Crew log declarations for the surface kind: one unit per surface.

The ``surface/``, ``thread/``, ``access/`` and ``status/`` types. A surface is an
artifact (a markdown doc or a canvas) that a person drives work from, and its unit
holds everything about it that is not the artifact's own content: which artifact it
is about, which conversation conducts it, the threads anchored on it, which parts
agents may change, and the status drawn over it. The surface record is the fold of
these entries (:mod:`kiro_crew.surfaces.record`).

Not to be confused with :mod:`kiro_crew.crew_log.entry_types_surfaces`, which uses
"surfaces" for the places an agent shows a person something (a crewmate's panel and
dashboard, a conversation's cards and guides) and declares session-kind types.

An **anchor** is a spot on the target in its adapter's own versioned format: shape or
section ids on a canvas, a block id, heading or quote in a doc. Its members are the
adapter's to define, so it is declared as an object with no fixed members here.

:mod:`kiro_crew.crew_log.entry_types` composes ``TYPES`` into the surface table and
re-exports this module's other public names.
"""

from __future__ import annotations

from kiro_crew.crew_log.entry_types_fields import (
    JSON_ARRAY,
    JSON_BOOL,
    JSON_OBJECT,
    JSON_STRING,
    EntryType,
    Field,
)

#: The adapters a target can be read through. Closed: a surface whose adapter this
#: build does not know cannot be opened correctly, so the writer refuses it rather
#: than letting a reader guess.
SURFACE_ADAPTERS: tuple[str, ...] = ("canvas", "md", "generic-file")

#: What an access rule says about the anchor it names.
ACCESS_RULES: tuple[str, ...] = ("allow", "deny")

#: The progress states an agent can draw on a spot. Open: a new state is additive,
#: and a reader that does not know one still shows its label.
STATUS_STATES: tuple[str, ...] = ("running", "waiting", "blocked", "done", "failed")

SURFACE_OPENED_TYPE = "surface/opened"
SURFACE_CONDUCTOR_SET_TYPE = "surface/conductor_set"
SURFACE_TARGET_CHANGED_TYPE = "surface/target_changed"
THREAD_OPENED_TYPE = "thread/opened"
THREAD_ANCHOR_CHANGED_TYPE = "thread/anchor_changed"
THREAD_CLOSED_TYPE = "thread/closed"
ACCESS_SET_TYPE = "access/set"
STATUS_SET_TYPE = "status/set"
STATUS_CLEARED_TYPE = "status/cleared"


def _target(*, required: bool) -> Field:
    return Field(
        "target",
        JSON_OBJECT,
        required=required,
        fields=(
            Field(
                "adapter",
                JSON_STRING,
                required=True,
                enum=SURFACE_ADAPTERS,
                enum_closed=True,
                note="How the target is read, written and anchored.",
            ),
            Field("artifact", JSON_STRING, required=True, note="The target artifact's slug."),
        ),
        note="The artifact this surface is about.",
    )


def _anchor(*, required: bool, note: str = "The spot on the target.") -> Field:
    return Field("anchor", JSON_OBJECT, required=required, note=note)


def _thread_id() -> Field:
    return Field("thread", JSON_STRING, required=True, note="The thread's id on this surface.")


TYPES: tuple[EntryType, ...] = (
    EntryType(
        type=SURFACE_OPENED_TYPE,
        summary="A surface was created over a target artifact.",
        fields=(
            _target(required=True),
            Field("name", JSON_STRING, note="The surface's display name."),
        ),
        note="The first entry of every surface unit.",
    ),
    EntryType(
        type=SURFACE_CONDUCTOR_SET_TYPE,
        summary="A conductor conversation was attached to the surface, or replaced.",
        fields=(
            Field(
                "conversation",
                JSON_STRING,
                required=True,
                note="The conductor conversation's slot key.",
            ),
            Field("agent", JSON_STRING, required=True, note="The agent it runs on."),
        ),
        note="The latest entry names the conductor; an earlier one is history.",
    ),
    EntryType(
        type=SURFACE_TARGET_CHANGED_TYPE,
        summary="The surface was pointed at another artifact.",
        fields=(_target(required=True),),
    ),
    EntryType(
        type=THREAD_OPENED_TYPE,
        summary="A thread started on a spot of the surface.",
        fields=(
            _thread_id(),
            _anchor(required=True),
            Field(
                "conversation",
                JSON_STRING,
                required=True,
                note="The thread's own conversation, where its messages live.",
            ),
            Field("agent", JSON_STRING, note="The agent the thread runs on."),
        ),
    ),
    EntryType(
        type=THREAD_ANCHOR_CHANGED_TYPE,
        summary="A thread's anchor was moved, found again, or lost.",
        fields=(
            _thread_id(),
            _anchor(required=False, note="The new spot. Absent when the anchor is lost."),
            Field("lost", JSON_BOOL, note="True when the spot can no longer be found."),
            Field(
                "last_text",
                JSON_STRING,
                note="The anchored text last seen, kept so a lost thread can be re-placed.",
            ),
        ),
        note=(
            "Carries either `anchor` or `lost: true`. The writer enforces that; a "
            "conditional requirement has no spelling in a declaration."
        ),
    ),
    EntryType(
        type=THREAD_CLOSED_TYPE,
        summary="A thread was resolved or removed.",
        fields=(_thread_id(),),
    ),
    EntryType(
        type=ACCESS_SET_TYPE,
        summary="The person changed which parts of the target agents may change.",
        fields=(
            Field(
                "default",
                JSON_STRING,
                required=True,
                enum=ACCESS_RULES,
                enum_closed=True,
                note="What applies to a spot no rule names.",
            ),
            Field(
                "rules",
                JSON_ARRAY,
                item_type=JSON_OBJECT,
                fields=(
                    _anchor(required=True),
                    Field(
                        "rule",
                        JSON_STRING,
                        required=True,
                        enum=ACCESS_RULES,
                        enum_closed=True,
                        note="Whether agents may change this spot.",
                    ),
                ),
                note="Per-anchor exceptions to the default.",
            ),
        ),
        note="Each entry replaces the whole access state; the latest one is in force.",
    ),
    EntryType(
        type=STATUS_SET_TYPE,
        summary="An agent showed progress on a spot of the surface.",
        fields=(
            _anchor(required=True),
            Field(
                "state",
                JSON_STRING,
                required=True,
                enum=STATUS_STATES,
                note="Where the work on this spot stands.",
            ),
            Field("label", JSON_STRING, note="Short text drawn beside the state, as text."),
            Field("conversation", JSON_STRING, note="The conversation doing the work."),
        ),
        note="Replaces any earlier status on the same anchor.",
    ),
    EntryType(
        type=STATUS_CLEARED_TYPE,
        summary="An agent cleared the progress shown on a spot.",
        fields=(_anchor(required=True),),
    ),
)
