"""The budget of the ``[Steering resources]`` load.

Claude Code, Codex, OpenCode and Pi get the project's steering from that load
(:func:`kiro_crew.context_assembly.agent_spec._load_steering_resources`), sent as
protected context at session start and after every compaction. The load keeps
whole documents, in load order, within the member-essentials limits that already
bound the same steering trees on a member session, and closes with one line
naming what it left out. The dashboard's per-chat steering list reads the same
decision, so the two cannot disagree on which documents reach the model.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TypeVar

from kiro_crew.context_assembly.markers import _MULTIBYTE_TABLE
from kiro_crew.member_essential_context import _MAX_DOCUMENTS, ESSENTIAL_MAX_CHARS

STEERING_RESOURCES_MAX_DOCUMENTS = _MAX_DOCUMENTS
STEERING_RESOURCES_MAX_CHARS = ESSENTIAL_MAX_CHARS
#: Most omitted documents the notice names; the rest are counted.
_OMISSION_NAMES = 10

_K = TypeVar("_K")


def budget_steering_documents(
    documents: Sequence[tuple[_K, str]],
) -> tuple[list[str], list[_K]]:
    """The parts the load joins with ``"\\n"``, and the keys of the documents left out.

    *documents* is ``(key, body)`` in load order. A document is kept whole or left
    out, never cut: one that would pass the character budget is left out and a
    later, smaller one may still fit. Every document past the document budget is
    left out. When any is left out, the last part is the omission notice, naming
    each left-out key as ``str(key)``. Lengths are charged as the prompt renders
    them (:func:`_rendered_len`), so the text the model receives fits the budget.
    """
    if _fits_whole(documents):
        return [body for _key, body in documents], []
    kept: list[int] = []
    used = 0
    for index, (_key, body) in enumerate(documents):
        if len(kept) >= STEERING_RESOURCES_MAX_DOCUMENTS:
            break
        cost = _rendered_len(body) + (1 if kept else 0)  # the joining newline
        # Charged against the notice that would follow if every document not kept so
        # far, and every later one, were left out: the most the notice can name.
        held = {*kept, index}
        names = [
            str(documents[i][0])
            for i in itertools.islice(
                (i for i in range(len(documents)) if i not in held), _OMISSION_NAMES
            )
        ]
        notice = _omission_notice(names, len(documents) - len(held))
        if used + cost + _rendered_len(notice) + 1 <= STEERING_RESOURCES_MAX_CHARS:
            kept.append(index)
            used += cost
    parts, omitted = _with_notice(documents, kept)
    if _rendered_len("\n".join(parts)) > STEERING_RESOURCES_MAX_CHARS:
        # shortcut: the notice names only the first left-out documents, so a smaller
        # left-out set can name longer paths; reserve the longest notice then.
        parts, omitted = _with_notice(
            documents, _fit(documents, STEERING_RESOURCES_MAX_CHARS - _NOTICE_RESERVE)
        )
    return parts, omitted


def _rendered_len(text: str) -> int:
    """*text*'s length once the prompt folds its multi-byte punctuation."""
    return len(text.translate(_MULTIBYTE_TABLE))


def _fits_whole(documents: Sequence[tuple[object, str]]) -> bool:
    """Whether every document fits the budget, joined."""
    return len(documents) <= STEERING_RESOURCES_MAX_DOCUMENTS and (
        sum(_rendered_len(body) for _key, body in documents) + max(len(documents) - 1, 0)
        <= STEERING_RESOURCES_MAX_CHARS
    )


def _notice_for(documents: Sequence[tuple[object, str]], omitted: list[int]) -> str:
    """The omission notice naming the documents at *omitted* indexes."""
    return _omission_notice([str(documents[i][0]) for i in omitted[:_OMISSION_NAMES]], len(omitted))


def _with_notice(
    documents: Sequence[tuple[_K, str]], kept: list[int]
) -> tuple[list[str], list[_K]]:
    """The *kept* bodies with the notice naming the rest, and the rest's keys."""
    held = set(kept)
    rest = [i for i in range(len(documents)) if i not in held]
    notice = _notice_for(documents, rest)
    return [documents[i][1] for i in kept] + [notice], [documents[i][0] for i in rest]


def _fit(documents: Sequence[tuple[object, str]], max_chars: int) -> list[int]:
    """Indexes of the whole documents, in order, that fit *max_chars* joined."""
    kept: list[int] = []
    used = 0
    for index, (_key, body) in enumerate(documents):
        cost = _rendered_len(body) + (1 if kept else 0)  # the joining newline
        if len(kept) < STEERING_RESOURCES_MAX_DOCUMENTS and used + cost <= max_chars:
            kept.append(index)
            used += cost
    return kept


def loader_budget_omitted(
    documents: Iterable[tuple[Path, Path, str | None]], excluded: Iterable[object]
) -> frozenset[Path]:
    """Resolved paths of the steering load's documents its budget leaves out.

    *documents* is :func:`~kiro_crew.context_assembly.agent_spec.steering_resource_documents`'s
    ``(path, resolved, body)``; *excluded* holds the resolved paths the load leaves
    out before the budget (switched off for the chat, loaded by the harness). The
    budget runs over the matched paths, as the load names them in its notice, and
    only its result is mapped to resolved paths.
    """
    off = {str(p) for p in excluded}
    sent = [
        (path, resolved, body)
        for path, resolved, body in documents
        if body is not None and str(resolved) not in off
    ]
    resolved_of = {path: resolved for path, resolved, _body in sent}
    _parts, omitted = budget_steering_documents([(path, body) for path, _r, body in sent])
    return frozenset(resolved_of[path] for path in omitted)


def _omission_notice(names: Sequence[str], total: int) -> str:
    """One bounded line naming *names* of the *total* steering documents left out."""
    from kiro_crew.folder_steering import _notice_path

    shown = ", ".join(_notice_path(n) for n in names)
    more = total - len(names)
    if more > 0:
        shown += f" and {more} more"
    return (
        f"[STEERING RESOURCES OMISSION: {total} steering document(s) were left out "
        f"-- the {STEERING_RESOURCES_MAX_DOCUMENTS}-document, "
        f"{STEERING_RESOURCES_MAX_CHARS:,}-character steering budget was reached: {shown}. "
        f"The standards above are incomplete; read a left-out file yourself when the "
        f"task needs it.]"
    )


def _longest_notice() -> int:
    """The longest notice and its joining newline: every name at the path bound."""
    from kiro_crew.folder_steering import _MAX_NOTICE_PATH_LEN

    return len(_omission_notice(["x" * _MAX_NOTICE_PATH_LEN] * _OMISSION_NAMES, 10**12)) + 1


_NOTICE_RESERVE = _longest_notice()
