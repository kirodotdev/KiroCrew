"""The one conversion and the one cap report for standalone hook files.

Both readers of standalone ``*.json`` hook files use it: the user's own
``~/.kiro/hooks`` (``spec_hooks.user_hook_files``) and a checkout's ``.kiro/hooks``
(``project_hook_files``). Each file is converted once per content, its per-file cap
overflow is recorded beside it, and a cap that cut hooks is warned about and
SEL-audited once per changed snapshot, so neither reader can drop hooks silently.
The caches stay in :mod:`kiro_crew.agent_sdk.spec_hooks`, bounded there.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any, Callable

from kiro_crew.hooks import ScriptHook

logger = logging.getLogger("kiro_crew.agent_sdk.spec_hooks")


def convert_hook_file(
    key: tuple[str, str],
    agent_id: str,
    origin: str,
    documents: Callable[[], list[Any] | None],
) -> tuple[tuple[ScriptHook, ...], bool]:
    """One file's hooks, converted once per *key* (path and content digest), and
    whether its own per-file cap cut a hook it would have converted.

    *documents* is called only when the file is not cached. ``_from_documents`` runs
    the screening a spec array gets; a disabled, confirm-only, unknown-trigger or
    bad-matcher document takes its own reject path and is never a cap overflow.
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
                for h in spec_hooks._from_documents(agent_id, docs, [], overflow)
            )
            if docs
            else ()
        )
        if len(spec_hooks._user_file_cache) >= spec_hooks._CACHE_MAX:
            spec_hooks._user_file_cache.clear()
            spec_hooks._user_file_doc_counts.clear()
        spec_hooks._user_file_cache[key] = cached
        spec_hooks._user_file_doc_counts[key] = bool(overflow)
    return cached, bool(spec_hooks._user_file_doc_counts.get(key))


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
        parts.append(f"more than {hooks_cap} hooks (only the first {hooks_cap} run)")
    reason = (
        f"{label} exceed the caps: "
        + " and ".join(parts)
        + "; the rest will not run or gate auto-approval"
    )
    logger.warning("%s: %s", label, reason)
    # circular import: agent imports hooks, which spec_hooks imports at load time.
    from kiro_crew.agent import _sel_hook_rejected

    _sel_hook_rejected(label.replace(" ", "_"), "", reason, field="caps")
