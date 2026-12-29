"""``dashboard.session_favorites``: saved ways to start a dashboard chat.

A favorite names what a new chat starts with (an agent template or a Bot, a
model, a reasoning effort and a memory mode) so the Sessions create menu can
start it in one pick. It is a starting point, never a grant: the create route
applies the same checks to a favorite's fields as to a hand-picked chat.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
"""

from __future__ import annotations

import logging
import os as _os
import re as _re
from dataclasses import dataclass, field

from kiro_crew.config.fields import _meta
from kiro_crew.effort import EFFORT_LEVELS

logger = logging.getLogger("kiro_crew.config.loader")

#: Most favorites kept: each is one row of the create menu's flyout.
SESSION_FAVORITES_MAX = 20
#: The over-long list last reported, as ``(count past the cap, hash of those rows)``:
#: the gateway loads config repeatedly, so one stored list is said once, not on every
#: load. It holds at most that one entry, and a different over-long list is said again.
_OVERFLOW_WARNED: set[tuple[int, int]] = set()
SESSION_FAVORITE_LABEL_MAX_LEN = 80
SESSION_FAVORITE_PROJECT_MAX_LEN = 4096
SESSION_FAVORITE_MODEL_MAX_LEN = 255
SESSION_FAVORITE_AGENT_MAX_LEN = 128
#: The longest JSON spelling of one character the validator counts: a character
#: outside the Basic Multilingual Plane, escaped as a ``\uXXXX\uXXXX`` surrogate
#: pair (what Python's ``json.dumps`` sends by default). No spelling of one code
#: point is longer, so a list sized with it fits whichever client sent it.
_JSON_MAX_BYTES_PER_CHAR = 12
#: The most bytes one accepted list takes as a JSON request body: every free-text
#: field at its cap, at the longest spelling of each character, plus a fixed
#: allowance per favorite for its keys, its enum values and the punctuation. The
#: settings PUT sizes its body cap from this.
SESSION_FAVORITES_MAX_JSON_BYTES = SESSION_FAVORITES_MAX * (
    _JSON_MAX_BYTES_PER_CHAR
    * (
        SESSION_FAVORITE_LABEL_MAX_LEN
        + SESSION_FAVORITE_AGENT_MAX_LEN
        + SESSION_FAVORITE_MODEL_MAX_LEN
        + SESSION_FAVORITE_PROJECT_MAX_LEN
    )
    + 512
)

#: ``""`` is "no choice": the create applies the usual default.
SESSION_FAVORITE_AGENT_KINDS: tuple[str, ...] = ("", "member", "template")
#: ``""`` follows the person's ``dashboard.default_memory_mode``, as a plain New
#: does. No ``"persistent"``: only an explicit Incognito or Temporary choice
#: overrides that default. Spelled out because this package may not import the
#: session layer; ``test_session_favorites`` pins the non-empty ones to
#: ``execution_context.MEMORY_MODES``.
SESSION_FAVORITE_MEMORY_MODES: tuple[str, ...] = ("", "incognito", "temporary")
#: ``""`` is the model's own default level.
SESSION_FAVORITE_EFFORTS: tuple[str, ...] = ("", *EFFORT_LEVELS)

# An agent template or Bot name, as the agent picker hands it to the create:
# bounded, no path separator. The create route resolves it against the roster.
_AGENT_NAME_RE = _re.compile(r"^[^\x00-\x1f\x7f/\\]{1,%d}$" % SESSION_FAVORITE_AGENT_MAX_LEN)
_CONTROL_RE = _re.compile(r"[\x00-\x1f\x7f]")


@dataclass
class SessionFavorite:
    """One saved way to start a dashboard chat."""

    label: str = field(
        default="",
        metadata=_meta(
            "Label",
            "Name shown in the create menu. Empty = the menu shows the agent, model, "
            "effort and mode instead.",
        ),
    )
    agent: str = field(
        default="",
        metadata=_meta(
            "Agent",
            "Agent template or Bot the chat starts with. Empty = the default agent.",
        ),
    )
    agent_kind: str = field(
        default="",
        metadata=_meta(
            "Agent kind",
            "'template' for an agent template, 'member' for a Bot. Empty = the "
            "agent name is resolved as a plain New chat would resolve it.",
            enum=list(SESSION_FAVORITE_AGENT_KINDS),
        ),
    )
    model: str = field(
        default="",
        metadata=_meta(
            "Model",
            "Model the chat starts on, as the model picker names it. Empty = the " "usual default.",
        ),
    )
    reasoning_effort: str = field(
        default="",
        metadata=_meta(
            "Reasoning effort",
            "Reasoning effort the chat starts on. Empty = the model's own default.",
            enum=list(SESSION_FAVORITE_EFFORTS),
        ),
    )
    memory_mode: str = field(
        default="",
        metadata=_meta(
            "Memory mode",
            "'incognito' reads memory but does not write it, 'temporary' neither "
            "reads nor writes. Empty = the Default Memory Mode, as for a plain New "
            "chat.",
            enum=list(SESSION_FAVORITE_MEMORY_MODES),
        ),
    )
    project: str = field(
        default="",
        metadata=_meta(
            "Project",
            "Project directory the chat starts in, for an agent template that "
            "project's own spec defines. Set only with agent_kind 'template'. Empty = the "
            "chat starts where a plain New chat would.",
        ),
    )


def _project_ok(project: str) -> bool:
    """An absolute directory path, as the create's own project check takes it."""
    return (
        len(project) <= SESSION_FAVORITE_PROJECT_MAX_LEN
        and not _CONTROL_RE.search(project)
        and _os.path.isabs(project)
    )


def session_favorite_from_raw(entry: object) -> tuple[SessionFavorite | None, str]:
    """Validate one favorite; return ``(favorite, "")`` or ``(None, field)``.

    *field* names the first key that failed, for the settings editor's error
    and for a test to assert on. Strings are edge-trimmed, except ``project``: a
    directory's name may end in a space. Nothing else is rewritten, so what saves
    is what the create menu sends.
    """
    if not isinstance(entry, dict):
        return None, "entry"
    values: dict[str, str] = {}
    for key in ("label", "agent", "agent_kind", "model", "reasoning_effort", "project"):
        raw = entry.get(key, "")
        if raw is None:
            raw = ""
        if not isinstance(raw, str):
            return None, key
        values[key] = raw if key == "project" else raw.strip()
    memory_mode = entry.get("memory_mode", "")
    if memory_mode is None:
        memory_mode = ""
    if not isinstance(memory_mode, str) or memory_mode not in SESSION_FAVORITE_MEMORY_MODES:
        return None, "memory_mode"

    label = values["label"]
    if len(label) > SESSION_FAVORITE_LABEL_MAX_LEN or _CONTROL_RE.search(label):
        return None, "label"
    agent = values["agent"]
    if agent and not _AGENT_NAME_RE.fullmatch(agent):
        return None, "agent"
    agent_kind = values["agent_kind"]
    # A kind says which namespace `agent` is read from, so a kind with no
    # agent is a half-written favorite. An agent with no kind keeps the
    # create route's name-only resolution.
    if agent_kind not in SESSION_FAVORITE_AGENT_KINDS or (agent_kind and not agent):
        return None, "agent_kind"
    model = values["model"]
    # Any id the model list advertises, as the create route takes any string: a
    # harness's id may carry quotes and commas (`["deepseek-official","deepseek-v4-flash"]`).
    # Bounded and control-free, so it stays one line in the menu.
    if len(model) > SESSION_FAVORITE_MODEL_MAX_LEN or _CONTROL_RE.search(model):
        return None, "model"
    if values["reasoning_effort"] not in SESSION_FAVORITE_EFFORTS:
        return None, "reasoning_effort"
    # The project a template is read from, so it rides only with a template: the
    # create resolves the name there, and refuses a directory it cannot use.
    project = values["project"]
    if project and (agent_kind != "template" or not _project_ok(project)):
        return None, "project"
    # A favorite that names nothing would start the same chat as New.
    if not (agent or model or values["reasoning_effort"] or memory_mode):
        return None, "entry"
    return (
        SessionFavorite(
            label=label,
            agent=agent,
            agent_kind=agent_kind,
            model=model,
            reasoning_effort=values["reasoning_effort"],
            memory_mode=memory_mode,
            project=project,
        ),
        "",
    )


def session_favorite_key(favorite: SessionFavorite) -> tuple[str, ...]:
    """What makes two favorites the same one: every field, the label included.

    The list holds each favorite once. The settings editor finds a row again by
    its value when another tab changed the list, so two identical rows would let
    a change meant for one land on the other.
    """
    return (
        favorite.label,
        favorite.agent,
        favorite.agent_kind,
        favorite.model,
        favorite.reasoning_effort,
        favorite.memory_mode,
        favorite.project,
    )


def session_favorites_unchanged(stored: object, base: object) -> bool:
    """Whether *base*, the list a whole-list write was built on, is still *stored*.

    Both are read as the loader reads them, so a list taken from the settings GET
    matches the stored list it was served from, order included.
    """
    return [session_favorite_key(f) for f in _coerce_session_favorites(stored)] == [
        session_favorite_key(f) for f in _coerce_session_favorites(base)
    ]


def _coerce_session_favorites(raw: object) -> list[SessionFavorite]:
    """Coerce ``dashboard.session_favorites``, dropping malformed entries.

    Fail-open per entry, like the other dashboard lists: a hand-edited bad row
    costs that row, never the whole config load, and a repeated favorite keeps
    its first copy. The settings PUT refuses the same rows instead
    (``session_favorite_from_raw``, ``session_favorite_key``), so a save that
    succeeds is one this keeps.
    """
    if not isinstance(raw, list):
        return []
    out: list[SessionFavorite] = []
    # Keys of the kept rows only, so this stays within the cap however long the
    # stored list is; the rows past it are counted and hashed, never kept.
    seen: set[tuple[str, ...]] = set()
    over = 0
    # The warning state lives in this process only, so the process-seeded hash()
    # is enough to tell one dropped tail from another.
    dropped = 0
    for entry in raw:
        favorite, _failed = session_favorite_from_raw(entry)
        if favorite is None:
            continue
        key = session_favorite_key(favorite)
        if key in seen:
            continue
        if len(out) < SESSION_FAVORITES_MAX:
            seen.add(key)
            out.append(favorite)
            continue
        over += 1
        dropped = hash((dropped, key))
    said = (over, dropped)
    if over and said not in _OVERFLOW_WARNED:
        _OVERFLOW_WARNED.clear()
        _OVERFLOW_WARNED.add(said)
        logger.warning(
            "dashboard.session_favorites holds %d favorites past the %d kept; they are "
            "ignored, and the next save from Settings drops them. Remove them from "
            "config.json to keep the ones you want.",
            over,
            SESSION_FAVORITES_MAX,
        )
    return out
