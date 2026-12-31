"""A checkout's standalone ``.kiro/hooks/*.json`` hooks, run on KAS once the folder is on.

The files ``kiro-cli chat --agent-engine v3`` runs from a trusted project. They run
under the same per-folder choice as a folder agent's own ``hooks``
(:func:`kiro_crew.project_hooks_consent.consented_project_hook_files`): the owner's
Turn on in Crew, bound to a fingerprint that covers these files, or kiro-cli's trust
of the folder. Off, nothing here runs.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from kiro_crew.agent_sdk.hook_file_conversion import (
    audit_cap_truncation,
    capped_in_file_order,
    convert_hook_file,
)
from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, ScriptHook

logger = logging.getLogger("kiro_crew.agent_sdk.spec_hooks")

#: The ``spec_origin`` of a hook from a checkout's ``.kiro/hooks/*.json`` files. Not
#: ``"user"`` or ``"project"``: the shell deny list vets it in full, and it gets
#: the payload a ``~/.kiro/hooks`` file's hook gets.
PROJECT_FILE_ORIGIN = "project_file"


def project_hook_files_for_gating(checkout: str | None) -> list[ScriptHook]:
    """*checkout*'s running ``.kiro/hooks/*.json`` hooks, from the scan the consent was
    checked against (:func:`kiro_crew.project_hooks_consent.consented_project_hook_files`).

    The one reader of these files for every caller that fires them or decides
    gating. A read failure under a yes RAISES
    (:class:`kiro_crew.project_hooks_consent.HookFilesUnreadable`), so the caller
    fails toward gating: the projection withholds every auto-approval, a turn refuses
    its permission requests as it does for an unreadable agent spec, and a batch is
    re-projected or marked. Each file is converted like a ``~/.kiro/hooks`` file
    (``spec_hooks.user_hook_files``), under its own governance name
    ``projectfile:<stem>``. Bounded by ``spec_hooks._MAX_SPEC_HOOKS``.
    ``test_kas_project_hook_files`` pins that the gating modules call no other reader.
    """
    if not checkout:
        return []
    from kiro_crew.project_hooks_consent import consented_project_hook_files

    consented = consented_project_hook_files(checkout)
    return _converted(checkout, consented.documents, consented.names)


def _converted(
    checkout: str, files: list[tuple[str, list[Any]]], names: list[str] | None = None
) -> list[ScriptHook]:
    """*files*' hook documents as script hooks, each file converted once per content
    (:func:`~kiro_crew.agent_sdk.hook_file_conversion.convert_hook_file`).

    With *names* (every file name the scan listed), a cap that cut files or hooks is
    reported once per changed snapshot, as for ``~/.kiro/hooks``.
    """
    # circular import: spec_hooks imports this module's caller at load time.
    from kiro_crew.agent_sdk import spec_hooks

    converted: list[tuple[ScriptHook, ...]] = []
    snapshot = hashlib.sha256(json.dumps([checkout, names or []]).encode())
    hooks_truncated = False
    for name, documents in files:
        try:
            body = json.dumps(documents, sort_keys=True, default=str).encode()
        except (TypeError, ValueError):
            continue
        digest = hashlib.sha256(body).hexdigest()
        snapshot.update(digest.encode("ascii"))
        cached, over_cap = convert_hook_file(
            (f"project:{checkout}:{name}", digest),
            f"projectfile:{Path(name).stem}",
            PROJECT_FILE_ORIGIN,
            functools.partial(list, documents),
            Path(name).name,
        )
        hooks_truncated = hooks_truncated or over_cap
        converted.append(cached)
    # Global cap across files: more convertible hooks than will run.
    out, capped = capped_in_file_order(converted, spec_hooks._MAX_SPEC_HOOKS)
    hooks_truncated = hooks_truncated or capped
    dropped_files = max(0, len(names or []) - spec_hooks._MAX_HOOK_FILES)
    if names is not None and (dropped_files or hooks_truncated):
        audit_cap_truncation(
            "project hook files",
            snapshot.hexdigest(),
            _truncation_audited,
            dropped_files=dropped_files,
            hooks_truncated=hooks_truncated,
        )
    return out


#: The snapshots a cap truncation was already reported for, so it is said once.
_truncation_audited: set[str] = set()


def converted_project_hook_files(
    checkout: str | None, documents: list[tuple[str, list[Any]]]
) -> list[ScriptHook]:
    """*documents* (``project_hooks_consent.folder_gate_state``'s scan of *checkout*'s
    ``.kiro/hooks/*.json``) as the hooks they WOULD run, whatever the choice.

    For the notice row, which lists the commands before the owner turns them on.
    Nothing fires from it: :func:`project_hook_files_for_gating` reads the consented scan.
    """
    if not checkout:
        return []
    try:
        return _converted(checkout, documents)
    except Exception:  # noqa: BLE001 - a notice read must never fail the turn
        logger.debug("project hook files could not be listed", exc_info=True)
        return []


def project_files_pre_tool(checkout: str | None) -> bool:
    """Whether *checkout*'s running ``.kiro/hooks`` files hold a PreToolUse hook.

    A gating read: files that cannot be read count as holding one, so the batch is
    marked and a scheduled turn re-projects it.
    """
    try:
        hooks = project_hook_files_for_gating(checkout)
    except Exception:  # noqa: BLE001 - fail toward gating, see the docstring
        logger.info("project hook files could not be read; the batch is marked as gated")
        return True
    return any(
        h.enabled and h.event == HOOK_EVENT_PRE_TOOL_USE and h.command.strip() for h in hooks
    )
