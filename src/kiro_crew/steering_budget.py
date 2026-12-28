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

from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TypeVar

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
    each left-out key as ``str(key)``. When the documents and that notice together
    pass the budget, the documents are chosen again within the budget less the
    longest notice, so the joined text always fits the budget.
    """
    kept = _fit(documents, STEERING_RESOURCES_MAX_CHARS)
    if len(kept) == len(documents):
        return [body for _key, body in documents], []
    parts, omitted = _with_notice(documents, kept)
    if len("\n".join(parts)) > STEERING_RESOURCES_MAX_CHARS:
        parts, omitted = _with_notice(
            documents, _fit(documents, STEERING_RESOURCES_MAX_CHARS - _NOTICE_RESERVE)
        )
    return parts, omitted


def _with_notice(
    documents: Sequence[tuple[_K, str]], kept: list[int]
) -> tuple[list[str], list[_K]]:
    """The *kept* bodies with the notice naming the rest, and the rest's keys."""
    held = set(kept)
    omitted = [documents[i][0] for i in range(len(documents)) if i not in held]
    notice = _omission_notice([str(k) for k in omitted[:_OMISSION_NAMES]], len(omitted))
    return [documents[i][1] for i in kept] + [notice], omitted


def _fit(documents: Sequence[tuple[object, str]], max_chars: int) -> list[int]:
    """Indexes of the whole documents, in order, that fit *max_chars* joined."""
    kept: list[int] = []
    used = 0
    for index, (_key, body) in enumerate(documents):
        cost = len(body) + (1 if kept else 0)  # the joining newline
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
    out before the budget (switched off for the chat, loaded by the harness).
    """
    off = {str(p) for p in excluded}
    sent = [
        (resolved, body)
        for _path, resolved, body in documents
        if body is not None and str(resolved) not in off
    ]
    return frozenset(budget_steering_documents(sent)[1])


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
