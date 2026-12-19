"""An app's own agents' pooled tasks run unattended (App Kit level 44).

``ctx.turns.pool().run(..., unattended=True)`` (``apps/agent_turn_pool.py``) on the
controls of ``agent_turn_limits``. The owner's ruling (D14, option A): an app that
declares ``unattended`` (shown at install) may have a task's calls approved with nobody
watching, only when the tool is on the task's allowlist, every path is inside the app's
own work dir and ``POLICY ∩ PROFILE`` does not deny it; everything else is refused and
never asked, and every allow and refusal writes an SEL row. The model is chat's worker
auto-approve (``worker_auto_approve``), whose grant this reuses.

* **Declared, approved, enabled.** ``permissions.unattended`` (``unattended_grant``: shown
  at install, held on an update that adds it), read before every task with the owner's
  approval and sealed enable (``flag_grant.FlagGrant.refusal``).
* **Its own work dir.** The task names a work dir, a directory under the app's data
  directory and never that directory itself, whose top holds the app's own files the
  gateway reads (:func:`work_dir_root_refusal`).
* **A grant of the task's own.** :func:`hold_task_grant` holds
  ``worker_auto_approve.hold_turn_grant``: ``SafetyOverride.activate_scoped``, refused when
  the approval-mode policy denies ``yolo``, SEL-audited before it exists, capped at 24h
  and ended by every teardown of the app.
* **Every permission request** (:func:`unattended_refusal`, the unattended half of
  ``TaskControls.floor``, after the allowlist): the grant must still be live and every
  path the call touches inside the task's work dir (:func:`work_dir_refusal_for_call`),
  so only a built-in whose files its arguments name can pass, never an MCP tool; then a
  critical SEL row is written before anything else runs, and the hook gate judges the
  call with no approver behind it (``_resolve_permission``'s headless path): a
  ``POLICY ∩ PROFILE`` deny refuses it, a call that only a person may approve is refused,
  and the rest is approved, unless the grant has ended by the time the approval is sent
  (:func:`grant_ended`, ``_resolve_permission``'s ``turn_withdrawal``, read again by the
  transport under its write lock). No prompt is ever shown.

Nothing here names an app.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from typing import Any

from kiro_crew.apps.agent_turn_limits import call_names

logger = logging.getLogger(__name__)

#: ``metadata.mechanism`` of a request refused because the task's grant has lapsed or
#: was revoked.
MECHANISM_GRANT = "unattended_grant"
#: ... one refused because a path it touches is not inside the work dir, or cannot be told.
MECHANISM_WORK_DIR = "unattended_work_dir"
#: ... one refused because its approval could not be recorded first.
MECHANISM_AUDIT = "unattended_audit"

#: Built-ins whose files are the paths their arguments name, a directory covering what is
#: in it (kiro-cli's names; a KAS id answers to one of these through
#: ``tool_names.builtin_names``). ``code`` is not one: its language server picks files
#: the arguments do not name.
_FILE_TOOLS = frozenset({"fs_read", "fs_write", "grep", "glob"})
#: Built-ins with no effect outside the model, so a call naming no path touches nothing.
#: ``web_fetch`` and ``web_search`` are not: they reach out of the host, and what they
#: send cannot be told from a path.
_PATHLESS_TOOLS = frozenset({"thinking"})
#: ACP kinds that put a call on a file plane, whatever its name says.
_FILE_KINDS = frozenset({"read", "edit", "delete", "move", "search"})


def _asks_every_call() -> dict[str, frozenset[str]]:
    """Per harness, the built-ins it raises a permission request for on every call.

    As captured live (``test/fixtures/acp_frames/{kiro,kas}/*-live.jsonl``): kiro-cli
    runs its reads and searches inside the session's folder (``fs_read``, ``grep``,
    ``glob``, ``code``, ``introspect``, ``todo_list``, ``goal``) with no request, KAS
    asks for a read, a grep, a write and a shell command. Only a tool here can be
    judged by an unattended task's floor; a built-in not captured asking is not here.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO

    return {
        ACP_BACKEND_KIRO: frozenset(
            {
                "execute_bash",
                "fs_write",
                "knowledge",
                "use_aws",
                "web_fetch",
                "web_search",
                "use_subagent",
            }
        ),
        ACP_BACKEND_KAS: frozenset({"fs_read", "grep", "fs_write", "execute_bash"}),
    }


def unattended_backend_override(selected: str | None) -> str | None:
    """The harness an unattended task's cold claim is sent to instead of *selected*, or None.

    A task on a harness whose permission requests are not captured (:func:`_asks_every_call`)
    runs on KAS, whose are, so the owner's chosen harness keeps every chat and an app's
    unattended task still runs; one on a known harness keeps it (None).
    """
    if isinstance(selected, str) and selected in _asks_every_call():
        return None
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    return ACP_BACKEND_KAS


def unasked_tools_refusal(declared: object, harness: str | None) -> str:
    """Why an unattended task's agent could make a call its floor never sees, or ``""``.

    A call that raises no permission request runs with no allowlist, work-dir, grant or
    gate check and no SEL row, so the agent may declare only built-ins *harness* asks
    about on every call (:func:`_asks_every_call`), and no MCP tool, which a harness can
    run unasked and an unattended task never approves. The spec read is the one the
    task runs: on kiro-cli its own launch copy, which carries only the MCP tools the
    app declared (``agent_launch._declared_tools_only``), so a tool the gateway adds is
    neither run nor judged. A harness that is not a known one, by its positive identity,
    refuses; so does a spec declaring every built-in, or a name that is no built-in's.
    """
    from kiro_crew.apps.agent_turn_limits import _ALL, _ALL_BUILTINS, _builtin, _server_ref

    asking = _asks_every_call().get(harness) if isinstance(harness, str) else None
    if asking is None:
        return "an unattended task runs only on a harness whose permission requests are known"
    if declared == _ALL:
        return "the agent declares every tool, and some run without a permission request"
    unasked: list[str] = []
    for raw in declared if isinstance(declared, list) else ():
        if not isinstance(raw, str):
            continue
        if raw == _ALL or raw in _ALL_BUILTINS:
            return "the agent declares every built-in, and some run without a permission request"
        if _server_ref(raw) is not None:
            return "the agent declares an MCP tool, which an unattended task never approves"
        name = _builtin(raw) or raw[:64]
        if name not in asking and name not in unasked:
            unasked.append(name)
    if unasked:
        return (
            f"the agent's {', '.join(unasked)} run without a permission request on this "
            "harness, so an unattended task could not judge them: take them out of the agent"
        )
    return ""


def _is_shell(event: Any, names: tuple[str, ...]) -> bool:
    from kiro_crew.platform.tool_names import policy_aliases

    tool = str(getattr(event, "tool_name", "") or "")
    return (
        getattr(event, "is_shell", False) is True
        or getattr(event, "tool_kind", "") == "execute"
        or "execute_bash" in names
        or "execute_bash" in policy_aliases(tool)
    )


def _real_forms(path: str) -> set[str] | None:
    """Every link-resolved spelling of *path*, normalized; None when it cannot be told.

    The bounded resolver the gates share (``paths_resolver._resolved_forms_bounded``,
    which resolves a path that does not exist yet through its existing parents). The
    spellings keep their case: this answer approves a call, and a volume may tell two
    names apart by case alone, so a case-variant spelling of the work dir is not taken
    for it. Unknown for a blank path, a resolution that stalls or gives nothing (a UNC
    path), and on Windows a path with no drive.
    """
    import ntpath

    from kiro_crew.platform import allowed_paths
    from kiro_crew.security.paths_resolver import PathResolutionStalled, _resolved_forms_bounded

    if not path or (allowed_paths.ON_WINDOWS and not ntpath.splitdrive(path)[0]):
        return None
    try:
        resolved = _resolved_forms_bounded(path)
    except PathResolutionStalled:
        return None
    return {os.path.normpath(form) for form in resolved} or None


#: The searches whose own patterns can widen the tree they walk.
_SEARCH_TOOLS = frozenset({"glob", "grep"})
#: Argument keys of a search that name neither a path nor what it walks: grep's content
#: ``pattern`` (a regex matched inside files) and kiro-cli's stated purpose.
_SEARCH_TEXT_KEYS = {"grep": frozenset({"pattern"}), "glob": frozenset()}


def _search_reach_refusal(names: tuple[str, ...], raw: object) -> str:
    """Why a ``glob`` or ``grep`` call may walk past the path it names, or ``""``.

    kiro-cli joins a glob's ``pattern`` onto the root it names, so an absolute, ``~`` or
    ``..`` pattern starts a new root or climbs out of it
    (``tool_identity._glob_pattern_leaves_root``, the read-only tier's rule). Every
    other argument of a search, grep's file filter among them, is read the same way, and
    one this cannot read refuses; only grep's content pattern and the stated purpose are
    passed over.
    """
    from kiro_crew.hooks import _glob_pattern_leaves_root
    from kiro_crew.platform.tool_paths import TARGET_PATH_KEYS

    searches = set(names) & _SEARCH_TOOLS
    if not searches or not isinstance(raw, Mapping):
        return ""
    if "glob" in searches and not isinstance(raw.get("pattern"), str):
        return "the glob names no pattern this can read"
    skip = {"__tool_use_purpose", *TARGET_PATH_KEYS}
    if "glob" not in searches:
        skip |= _SEARCH_TEXT_KEYS["grep"]
    for key, value in raw.items():
        if key in skip:
            continue
        for item in value if isinstance(value, list) else (value,):
            if isinstance(item, (dict, list)):
                return "a search argument cannot be read"
            if isinstance(item, str) and _glob_pattern_leaves_root(item):
                return "a search pattern in the call reaches outside the path it names"
    return ""


def _within(path: str, root: str) -> bool:
    """Whether the normalized *path* is *root* or below it, compared case and all."""
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def work_dir_refusal_for_call(event: Any, root: str) -> str:
    """Why the call *event* may reach a path outside *root*, or ``""``. Blocking; fails closed.

    The paths a call touches are the ones the gate reads from its arguments, the walk the
    sensitive-path keystone and governance share (``tool_paths.edit_target_candidates``,
    with the image and batch spellings ``mate_held_scope`` reads). An MCP tool (its server
    does with its arguments what it likes, a file it names or not, now or later), a shell
    command, a web fetch or search, a built-in this module does not know the files of, a
    scan cut short or a path left relative to the gateway, a variable, and a file call
    that names no path are calls whose reach cannot be told, so they are not inside. An
    empty path scan proves nothing: only ``thinking`` is approved with no path. Each path is anchored at the
    task's work dir *root* (the session's directory, which Kiro and KAS resolve a
    relative path against) and resolved through every link, ``..`` included, bounded;
    every resolved spelling must be *root* or below it, compared case and all
    (:func:`_real_forms`), so a case-variant name is refused, never taken for *root*.
    *root* is the work dir as the pool checked it, and it is the boundary as given: one
    that resolves anywhere but to itself (a link put in its place) refuses every call. A
    search's own patterns must stay under the path it names (:func:`_search_reach_refusal`).
    """
    from kiro_crew.mate_held_scope import _anchored, _names_unscanned_targets
    from kiro_crew.platform.tool_paths import edit_target_candidates

    call = call_names(event)
    if call is None:
        return "the call's tool could not be identified, so the files it reaches cannot be told"
    server, names = call
    if server:
        return "an MCP tool's server decides which files it reaches, so they cannot be told"
    kind = getattr(event, "tool_kind", "") or ""
    diff_path = getattr(event, "diff_path", "") or ""
    file_call = bool(diff_path) or kind in _FILE_KINDS or bool(set(names) & _FILE_TOOLS)
    if _is_shell(event, names):
        return "a shell command can reach any file, so the files it touches cannot be told"
    if not set(names) & (_FILE_TOOLS | _PATHLESS_TOOLS):
        return "the files this tool reaches cannot be told from the call"
    raw = getattr(event, "raw_tool_params", None)
    if _names_unscanned_targets(raw):
        return "the call names files under keys the gate cannot read"
    reach = _search_reach_refusal(names, raw)
    if reach:
        return reach
    found = edit_target_candidates(
        raw if isinstance(raw, Mapping) else None, diff_path, tool_kind=kind
    )
    if found.truncated or found.unanchored:
        return "not every path in the call could be read"
    if not found:
        return "the call names no path, so the files it reaches cannot be told" if file_call else ""
    base = os.path.normpath(root) if root else ""
    if not base or _real_forms(root) != {base}:
        return "the app's work dir no longer resolves to the directory the task was given"
    roots = {base}
    for target in found:
        anchored = _anchored(target, root)
        forms = _real_forms(anchored) if anchored else None
        if forms is None:
            return "a path in the call could not be resolved"
        if not all(any(_within(form, base) for base in roots) for form in forms):
            return "a path in the call is outside the app's work dir"
    return ""


def work_dir_root_refusal(data_dir: str | os.PathLike[str] | None, cwd: str) -> str:
    """Why the checked work dir *cwd* cannot hold an unattended task, or ``""``. Blocking.

    It must be a directory below the app's data directory, never that directory
    itself: the gateway reads the app's own files at its top (``agent_mcp_policy.json``,
    which builds the agent's spec), and an unattended write there would choose the
    agent's later grants with nobody asked.
    """
    from pathlib import Path

    if data_dir is None:
        return "this app has no data directory to run a task in"
    try:
        root = Path(os.fspath(data_dir)).resolve(strict=True)
    except (OSError, TypeError, ValueError, RuntimeError):
        return "the app's data directory could not be resolved"
    if Path(cwd) == root:
        return (
            "an unattended task's work dir is a directory under the app's data "
            "directory, never the data directory itself"
        )
    return ""


def hold_task_grant(app: str, key: str, ttl_secs: float) -> tuple[str, str]:
    """``(scope, "")`` once *app*'s task *key* holds its grant, else ``("", why)``. Blocking.

    The declaration first (:data:`unattended_grant.UNATTENDED`), then the grant
    (``worker_auto_approve.hold_turn_grant``, named by the key's id after ``<app>-``),
    which reads the declaration again once it is registered.
    """
    from kiro_crew.apps import worker_auto_approve
    from kiro_crew.apps.unattended_grant import UNATTENDED

    refused = UNATTENDED.refusal(app)
    if refused:
        return "", f"the app's unattended grant is refused ({refused})"
    scope = worker_auto_approve.hold_turn_grant(
        app, key[len(app) + 1 :], ttl_secs=ttl_secs, holds=lambda name: not UNATTENDED.refusal(name)
    )
    return (
        (scope, "") if scope else ("", "the unattended grant could not be held under this policy")
    )


def grant_ended(scope: str) -> tuple[str, str] | None:
    """The refusal of a call whose task grant *scope* has ended, or None. Never raises.

    Asked by the floor and again right before the approval is sent: the TTL, a
    ``revoke_app`` and the approval-mode policy can each end the grant at any moment,
    the hook gate's awaits included. Cheap (``SafetyOverride.is_scope_active``, in
    memory), so the transport can read it under its write lock.
    """
    from kiro_crew.apps.worker_auto_approve import turn_grant_live

    if turn_grant_live(scope):
        return None
    return "the app's unattended grant has ended", MECHANISM_GRANT


def unattended_refusal(
    app: str, *, agent: str, key: str, scope: str, root: str, event: Any
) -> tuple[str, str] | None:
    """Why an unattended task's permission request *event* is refused, or None. Blocking.

    The task's grant must still be live and every path the call touches inside *root*;
    then a critical ``approval_pending`` row is written before the call goes on, and an
    unwritable one refuses it.
    """
    ended = grant_ended(scope)
    if ended is not None:
        return ended
    reason = work_dir_refusal_for_call(event, root)
    if reason:
        return reason, MECHANISM_WORK_DIR
    from kiro_crew.permission_floor import OUTCOME_PENDING_APPROVAL
    from kiro_crew.sel import sel

    try:
        # Audit-or-deny: nobody watches this approval, so its record comes first.
        sel().log_tool_invocation(
            session_key=key,
            agent=agent,
            source="app_agent_turn",
            tool_name=str(getattr(event, "title", "") or "unknown"),
            tool_kind=str(getattr(event, "tool_kind", "") or ""),
            outcome=OUTCOME_PENDING_APPROVAL,
            request_id=str(getattr(event, "request_id", "") or ""),
            metadata={"app": app, "unattended": True, "mechanism": MECHANISM_GRANT},
            critical=True,
        )
    except Exception:  # noqa: BLE001 - an approval nobody can see must be recorded
        logger.warning("%s: an unattended approval could not be recorded", app)
        return "this unattended approval could not be recorded, so it was refused", (
            MECHANISM_AUDIT
        )
    return None


__all__ = [
    "MECHANISM_AUDIT",
    "MECHANISM_GRANT",
    "MECHANISM_WORK_DIR",
    "grant_ended",
    "hold_task_grant",
    "unasked_tools_refusal",
    "unattended_backend_override",
    "unattended_refusal",
    "work_dir_refusal_for_call",
    "work_dir_root_refusal",
]
