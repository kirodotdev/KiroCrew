"""The one conversion and the one cap report for standalone hook files.

Both readers of standalone ``*.json`` hook files use it: the user's own
``~/.kiro/hooks`` (``spec_hooks.user_hook_files``) and a checkout's ``.kiro/hooks``
(``project_hook_files``). Each file is converted once per content, its per-file cap
overflow is recorded beside it, and a cap that cut hooks is warned about and
SEL-audited once per changed snapshot, so neither reader can drop hooks silently.
The caches stay in :mod:`kiro_crew.agent_sdk.spec_hooks`, bounded there.

Only these files may hold a tool matcher written as a regular expression, as the
engine reads one (:func:`_regex_matcher_ok`); such hooks come after their file's
other hooks in numbering, names, the cap and fire order. A document dropped for a
matcher neither rule reads is kept beside the file's hooks, so a dashboard chat can
name it (:data:`unread_hook_file_matchers`).
"""

from __future__ import annotations

import dataclasses
import logging
import re
from collections.abc import Iterable, Sequence
from contextvars import ContextVar
from typing import Any, Callable

from kiro_crew.hook_event_governance import with_stable_names
from kiro_crew.hooks import ScriptHook
from kiro_crew.validation import _PATTERN_MAX_LEN

logger = logging.getLogger("kiro_crew.agent_sdk.spec_hooks")

#: Characters that only a regular expression uses. A matcher with none of them that
#: the name/glob rule refuses (``sh;rm``, ``@github/create;issue``) is a malformed
#: name, not a regex, and stays dropped.
_REGEX_SYNTAX = frozenset("^$()[]{}|+\\")

#: The hook-document triggers whose matcher may be read as a regex.
_TOOL_TRIGGERS = ("PreToolUse", "PostToolUse")

#: While a dashboard chat's turn folds in the hook files, ``(file name, trigger,
#: matcher)`` of each enabled document in a loaded file that was dropped for its
#: matcher, so the chat can say which hooks do not run. Unset everywhere else.
unread_hook_file_matchers: ContextVar[list[tuple[str, str, str]] | None] = ContextVar(
    "kirocrew_unread_hook_file_matchers", default=None
)


def _regex_matcher_ok(matcher: object) -> bool:
    """Whether a hook file's tool *matcher* is written as a regular expression.

    The engine reads a hook file's ``matcher`` as a regex (AWS AI-DLC's guard is
    ``^(?!(?:read|fs_read|...)$)``, "every tool but the reads"). One that uses regex
    syntax, compiles, is a single line and is within the cap of the bounded match that
    runs it at fire time (``_PATTERN_MAX_LEN``) is kept in regex mode; a longer one
    could never match there, so it is dropped here, where the drop is reported.
    """
    if not isinstance(matcher, str) or not matcher or len(matcher) > _PATTERN_MAX_LEN:
        return False
    if any(ch in matcher for ch in "\n\r\x00") or not _REGEX_SYNTAX.intersection(matcher):
        return False
    try:
        re.compile(matcher)
    except (re.error, RecursionError, OverflowError):
        return False
    return True


def _unread_matchers(docs: Sequence[Any]) -> tuple[tuple[str, str], ...]:
    """``(trigger, matcher)`` of each enabled document of a known trigger in *docs*
    whose matcher neither the name/glob rule nor, on a tool trigger, the regex rule
    reads: the documents the conversion drops for their matcher.

    Only the documents the normalizer reads (``_MAX_SPEC_HOOK_DOCUMENTS``) count, and
    each matcher is kept to the regex cap (``_PATTERN_MAX_LEN``): a longer one is never
    read, and a notice shows less of it.
    """
    # circular import: spec_hooks imports this module at load time.
    from kiro_crew.agent import _KAS_TRIGGER_CANONICAL, _MAX_SPEC_HOOK_DOCUMENTS
    from kiro_crew.agent_sdk.spec_hooks import _matcher_ok

    unread = []
    for doc in docs[:_MAX_SPEC_HOOK_DOCUMENTS]:
        if not isinstance(doc, dict) or doc.get("matcher") is None or doc.get("enabled") is False:
            continue
        raw = doc.get("trigger")
        trigger = _KAS_TRIGGER_CANONICAL.get(raw.lower()) if isinstance(raw, str) else None
        matcher = doc["matcher"]
        if trigger is None or _matcher_ok(matcher):
            continue
        if trigger in _TOOL_TRIGGERS and _regex_matcher_ok(matcher):
            continue
        unread.append((trigger, str(matcher)[:_PATTERN_MAX_LEN]))
    return tuple(unread)


def _regex_only(doc: dict) -> bool:
    """Whether a normalized hook document loads only because its matcher reads as a regex."""
    # circular import: spec_hooks imports this module at load time.
    from kiro_crew.agent_sdk.spec_hooks import _matcher_ok

    return (
        doc.get("trigger") in _TOOL_TRIGGERS
        and "matcher" in doc
        and not _matcher_ok(doc["matcher"])
    )


def numbered_documents(
    docs: Sequence[dict], unfired: Iterable[str]
) -> tuple[list[dict], list[tuple[dict, str]]]:
    """*docs* in numbering order, and the stable name of each that takes a number.

    Every document that loads without a regex matcher comes first, numbered and named
    among themselves exactly as before regex matchers were read, so a ``hooks`` policy
    naming one keeps meaning it; regex-only ones follow, and one keeps its own name
    only when no other numbered document of the file has it. *unfired* triggers take neither.
    """
    skipped = frozenset(unfired)
    earlier = [d for d in docs if not _regex_only(d)]
    later = [d for d in docs if _regex_only(d)]
    named = [d for d in earlier if d.get("trigger") not in skipped]
    taken = {str(d.get("name") or "").strip().casefold() for d in named}
    return [*earlier, *later], [
        *with_stable_names(named),
        *((d, "" if name.casefold() in taken else name) for d, name in with_stable_names(later)),
    ]


def capped_in_file_order(
    files: Iterable[Sequence[ScriptHook]], cap: int
) -> tuple[list[ScriptHook], bool]:
    """A directory's hooks, file by file, at most *cap*, and whether the cap cut any.

    Every file's hooks that load without a regex matcher take the slots first, so a
    regex hook never takes the place of one that ran before; the kept hooks stay in
    file order, each file's regex hooks last within it.
    """
    flat = [hook for hooks in files for hook in hooks]
    first = sorted(range(len(flat)), key=lambda i: flat[i].matcher_mode == "regex")
    return [flat[i] for i in sorted(first[:cap])], len(flat) > cap


def convert_hook_file(
    key: tuple[str, str],
    agent_id: str,
    origin: str,
    documents: Callable[[], list[Any] | None],
    file_name: str = "",
) -> tuple[tuple[ScriptHook, ...], bool]:
    """One file's hooks, converted once per *key* (path and content digest), and
    whether its own per-file cap cut a hook it would have converted.

    *documents* is called only when the file is not cached. ``_from_documents`` runs
    the screening a spec array gets; a disabled, confirm-only, unknown-trigger or
    bad-matcher document takes its own reject path and is never a cap overflow. The
    bad-matcher ones are added to :data:`unread_hook_file_matchers`, under
    *file_name*, on every call, cached or not, while a chat's turn has it set.
    """
    # circular import: spec_hooks imports this module's callers at load time.
    from kiro_crew.agent_sdk import spec_hooks

    cached = spec_hooks._user_file_cache.get(key)
    if cached is None:
        docs = documents()
        overflow: list[int] = []
        cached = (
            tuple(
                dataclasses.replace(h, spec_origin=origin)
                for h in spec_hooks._from_documents(agent_id, docs, [], overflow, hook_file=True)
            )
            if docs
            else ()
        )
        if len(spec_hooks._user_file_cache) >= spec_hooks._CACHE_MAX:
            spec_hooks._user_file_cache.clear()
            spec_hooks._user_file_doc_counts.clear()
        spec_hooks._user_file_cache[key] = cached
        spec_hooks._user_file_doc_counts[key] = (bool(overflow), _unread_matchers(docs or ()))
    over_cap, unread = spec_hooks._user_file_doc_counts.get(key, (False, ()))
    sink = unread_hook_file_matchers.get()
    if sink is not None:
        sink.extend((file_name, trigger, matcher) for trigger, matcher in unread)
    return cached, over_cap


def audit_cap_truncation(
    label: str,
    snapshot: str,
    audited: set[str],
    *,
    dropped_files: int,
    hooks_truncated: bool,
) -> None:
    """Warn and SEL-audit that a cap cut *label*'s files or hooks, once per *snapshot*.

    A silent cut reads downstream as "there are no more hooks", and a dropped
    PreToolUse guard neither runs nor withholds auto-approval. The number of hooks
    dropped is not known (conversion stops at the cap), so the message names the cap.
    """
    from kiro_crew.agent_sdk import spec_hooks

    if snapshot in audited:
        return
    if len(audited) >= spec_hooks._CACHE_MAX:
        audited.clear()
    audited.add(snapshot)
    files_cap, hooks_cap = spec_hooks._MAX_HOOK_FILES, spec_hooks._MAX_SPEC_HOOKS
    parts = []
    if dropped_files:
        parts.append(f"more than {files_cap} files (only the first {files_cap} are read)")
    if hooks_truncated:
        parts.append(f"more than {hooks_cap} hooks (only {hooks_cap} run)")
    reason = (
        f"{label} exceed the caps: "
        + " and ".join(parts)
        + "; the rest will not run or gate auto-approval"
    )
    logger.warning("%s: %s", label, reason)
    # circular import: agent imports hooks, which spec_hooks imports at load time.
    from kiro_crew.agent import _sel_hook_rejected

    _sel_hook_rejected(label.replace(" ", "_"), "", reason, field="caps")
