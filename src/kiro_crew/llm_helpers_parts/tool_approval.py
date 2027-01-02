"""How a turn with no interactive approver answers a tool permission request.

The approval policies, resolving one permission request through the deny checks, the
hook gate and the transport floor, and refusing a call by steering the host first,
with the orphaned rejects a cancelled refusal leaves scheduled.

Served through :mod:`kiro_crew.llm_helpers`, which callers and tests import and
patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from enum import Enum
from typing import TYPE_CHECKING, Any

from kiro_crew import name_grant, permission_floor
from kiro_crew.agent_sdk.drivers.acp_turn_vocab import LLMEvent, LLMProvider
from kiro_crew.constants import (
    DENY_CAUSE_APPROVAL_TIMEOUT,
    DENY_CAUSE_INVALID_NAME,
    DENY_CAUSE_POLICY,
    DENY_CAUSE_SURFACE_POLICY,
    DENY_CAUSE_UNREADABLE_IDENTITY,
)
from kiro_crew.deny_notice import (
    DENY_CAUSE_APPROVAL_DEFERRED,
    DENY_CAUSE_TURN_ENDED,
    host_decline_why,
    host_reject_kwargs,
    steer_refusal_notice,
    told_cause,
    unreadable_identity_clause,
)
from kiro_crew.executors import run_in_tool_gate_pool
from kiro_crew.hooks import (
    _EDIT_TOOL_KIND,
    _normalize_tool_name,
    approver_present,
    effective_denied_regexes_from_config,
    hook_gate_kwargs,
    proven_fetch_url,
    title_is_trusted_mcp_identity,
    untruncated_shell_title,
)
from kiro_crew.late_approvals import ApprovalDeferred, LateApprovals, persons_yes_watch
from kiro_crew.llm_helpers_parts.tool_input_denials import (
    _MAX_SCANNABLE_TOOL_INPUT_CHARS,
    _edit_target_denial,
    _extract_tool_input_strings,
    _first_tool_input_denial,
    _path_tier_exempt,
    _title_denial,
)
from kiro_crew.permission_floor import OUTCOME_REJECTED_TRANSPORT_FLOOR
from kiro_crew.platform.tool_paths import (
    DOCUMENT_BODY_KEYS,
    FETCH_PATH_FREE_FIELDS,
)
from kiro_crew.platform.tool_paths import WRITE_PLANE_KINDS as _WRITE_PLANE_KINDS
from kiro_crew.platform.tool_paths import (
    command_shaped_strings,
    is_document_writing_tool,
    mcp_document_body_keys,
    split_document_bodies,
)
from kiro_crew.security import (
    is_denied_synthesized_target,
    redact_credentials,
    redact_exfiltration_urls,
    would_deny,
)
from kiro_crew.security.mcp_body_fields import (
    body_field_keys,
    body_field_match_refusal,
    is_kirocrew_server,
    named_size_refusal,
)
from kiro_crew.security.paths_resolver import bounded_judgment
from kiro_crew.security.readonly_bash import (  # noqa: F401 - the facade serves is_read_only_bash
    command_invokes_git,
    is_read_only_bash,
    looks_read_only_off_windows,
    may_write_through_git_flag,
)
from kiro_crew.tool_gate_busy import hook_gate_busy

if TYPE_CHECKING:
    from kiro_crew.dashboard.answering_mode import Answer
    from kiro_crew.dashboard.workflow_step_mode import RunLaunch
    from kiro_crew.hooks import HookManager
    from kiro_crew.tool_permission import Answer as PersonsAnswer

logger = logging.getLogger("kiro_crew.llm_helpers")


# ── Tool Approval Policies ──


class ToolApprovalPolicy(Enum):
    """How to handle tool permission requests during streaming.

    ``READ_ONLY`` is the dashboard "Reads" approval mode's semantics ported to
    surfaces that have no interactive approver: provably read-only calls are
    auto-approved through the SAME hook gate the Reads mode uses (deny floor
    first, then the read-only classifier), and every call that is not provably
    read-only is rejected — where the Reads mode would ask, this policy
    refuses. Requires ``hooks``; without a gate to classify with it fails
    closed and rejects everything, exactly like ``REJECT_ALL``.

    Only the classifier's own verdict approves under ``READ_ONLY``. The hook
    gate is asked ``classifier_only``, so its GRANT tiers — the operator's
    ``auto_approve_tools`` globs and the app-own-server rule, which vouch for
    the caller and say nothing about what the call does — are skipped rather
    than honoured, and an auto-approve is then trusted only when the result
    carries the classifier's ``read_only`` tag. A grant that shadows a
    read-only call therefore still gets the read approved (by the classifier),
    and a grant that shadows a write approves nothing.

    With no approver to catch an over-approval, ``classifier_only`` also
    restricts proof to HOST-TRUSTED facts: the recovered shell command judged
    by ``is_read_only_bash``, or a built-in the host knows to be read-only
    (``hooks._HOST_READ_ONLY_BUILTIN_TOOLS``) named by the non-model-authored
    ``_meta.kiro.toolName`` with no MCP server behind it, and only when the
    event carries ``mcp_identity_trusted`` (the pair came from the
    provenance-verified caches, not an inline payload). The agent-influenced
    ACP ``kind`` and the model-authored title may narrow but never prove, so a
    mutating tool labelled ``kind="read"``, a read-looking title, and any
    MCP-served tool (no host-trusted read-only marker exists for one) are
    rejected here where the interactive Reads mode would still ask.
    """

    AUTO_APPROVE = "auto_approve"
    REJECT_ALL = "reject_all"
    HOOK_BASED = "hook_based"
    READ_ONLY = "read_only"


#: Rejects scheduled while a deny site was being CANCELLED mid-steer. Strongly
#: referenced so the event loop cannot drop them before they answer the wire.
_orphan_rejects: set[asyncio.Task[Any]] = set()


class _HostCauses(list[str]):
    """The host's causes for one approver's no; *why* is the first one's own reason line."""

    why = ""


#: Open while an interactive approver is awaited (``approval_expiry_watch``). The
#: approver answers a bare ``bool``, so its ``False`` cannot say whether a person
#: refused or the prompt's window closed with nobody answering; the code where a
#: window closes says so here, through ``note_approval_expired``, and the code that
#: declines with nobody asked through ``note_host_declined``. A list rather
#: than a flag, so a wait the approver runs in a task of its own (which holds a
#: copy of this context) still marks the same holder.
_approval_expired: ContextVar[_HostCauses | None] = ContextVar(
    "tool_approval_expired", default=None
)


@contextmanager
def approval_expiry_watch() -> Iterator[_HostCauses]:
    """Watch one approver wait: the list it yields holds the host's cause once the host
    answered (``DENY_CAUSE_APPROVAL_TIMEOUT`` when the wait expired).

    Opened by the permission resolvers (``_resolve_permission``, and
    ``tool_permission.CallbackResponder``) around the approver they await.
    """
    holder = _HostCauses()
    token = _approval_expired.set(holder)
    try:
        yield holder
    finally:
        _approval_expired.reset(token)


def note_approval_expired() -> None:
    """Mark the approval being waited on as expired: nobody answered its prompt.

    Called where an approval window closes unanswered. Inside an
    ``approval_expiry_watch``, the refusal is then recorded as the host's and the
    model is told nobody answered, instead of both reading a person's no.
    Anywhere else it does nothing.
    """
    holder = _approval_expired.get()
    if holder is not None:
        holder.append(DENY_CAUSE_APPROVAL_TIMEOUT)


def note_host_declined(cause: str = "", why: str = "") -> None:
    """Mark the approval being waited on as declined by the host for *cause*, not by a person.

    No *cause* means the surface has nobody to ask. *why* is the reason line the model
    reads, where the approver knows more than the cause says.

    The counterpart of ``note_approval_expired`` for an approver that answers ``False``
    on its own. Outside an ``approval_expiry_watch`` it does nothing.
    """
    holder = _approval_expired.get()
    if holder is not None:
        if not holder:
            holder.why = why
        holder.append(cause or DENY_CAUSE_SURFACE_POLICY)


async def _steer_host_deny(
    provider: Any,
    event: Any,
    reason: str,
    *,
    cause: str,
    title: str = "",
    reason_sent: bool = False,
) -> str:
    """Tell the model, in-band, that the HOST denied this call -- not the person.

    A rejected permission reaches the model as kiro-cli's fixed "User denied tool
    execution", so without this it reads a refusal that never happened and
    abandons or routes around a call nobody objected to. Awaited immediately
    BEFORE each host-deny ``reject_tool`` in ``kiro_crew.llm_helpers``: while the permission
    request is still unanswered the turn is provably in flight, which is what
    gets the notice queued rather than dropped (see ``kiro_crew.deny_notice``).

    Every deny in ``kiro_crew.llm_helpers`` is a HOST verdict, but *cause* says which kind,
    and it is REQUIRED because the wrong noun sends the model the wrong way.
    ``DENY_CAUSE_POLICY`` is for a safety rule judging the call itself (an
    always-deny pattern, a hook deny, a withheld name grant): its notice appends
    class-specific remediation keyed off the reason and the model's own title.
    ``DENY_CAUSE_SURFACE_POLICY`` is for the surface refusing the call (the
    reject-all / read-only policies, the tool-free background one-liner): no
    remediation, because on a surface where the tool cannot run at all, telling
    the model which sanctioned command to run instead -- triggered by nothing
    more than a credential-shaped word in its own title -- would be a second
    wall. ``DENY_CAUSE_INVALID_NAME`` is for the empty title, the one deny the
    model can simply fix. The one genuine USER rejection
    (``interactive_rejected``) must NOT call this: there kiro-cli's wording is
    the truth, and "this was NOT a user action" would be a lie.
    ``test_llm_helpers_deny_notice`` walks those modules to keep both halves honest.

    *reason* may echo agent-authored text (a matched path, a hook's reason), so it
    is redacted here; the shared helper redacts the title. *title* overrides the
    event's own when a caller renders the call differently -- the channel agent
    stream (``kiro_crew.channel``) reuses this helper and names a permission
    request by ``event.text`` where ``event.title`` is empty. The reason is
    otherwise passed VERBATIM, as the chat runner does: a rule-authored refusal's
    fixed lead (``Blocked by security policy: ``, the unverifiable-path stall
    prefix) is the structural key ``deny_guidance.classify_deny`` reads before any
    text scan, and trimming it would let an agent-spelled path move a stall into
    the credential class. The synthetic reasons ``kiro_crew.llm_helpers`` authors carry no lead
    of their own, since the notice writes ``Blocked: <title>: <reason>`` itself,
    and a title-less call (the empty-title deny) is named rather than left as a
    bare colon. Best-effort by
    construction: ``steer_refusal_notice`` probes ``supports_refusal_steer`` and swallows
    every failure, so a backend without a steer channel behaves exactly as before
    and the caller's reject always runs. Returns the notice that reached the turn,
    or ``""`` when none did, so a caller can tell whether the model was told.
    *reason_sent* is True when the caller's reject carries
    :func:`~kiro_crew.deny_notice.host_reject_kwargs`'s reason (see
    :func:`~kiro_crew.deny_notice.build_refusal_steer_notice`).

    Cancellation mid-steer (a timed background turn, a stalled pipe hitting the
    turn deadline) must still answer the wire: a stranded
    ``session/request_permission`` blocks the backend forever and wedges every
    later turn behind it, and the caller's own ``reject_tool`` is the statement
    the cancellation skips. The reject is scheduled as a strongly referenced
    task (``_orphan_rejects`` keeps it alive, ``_orphan_reject_done`` retires it
    and reads its outcome) and this coroutine re-raises IMMEDIATELY. It does not
    wait for the reject, not even bounded: the cancellation IS the caller's
    deadline, and the pipe that stalled the steer is the pipe the reject drains
    into, so any wait here runs after the caller's budget is spent and stretches
    a declared bound (a 5 s ``run_bg_oneliner`` would resolve at 10 s). The
    event loop steps the orphan task while the caller unwinds. Whether it still
    reaches the wire depends on the caller's teardown: the multiplexed
    ``_ProviderBgSession.destroy()`` only releases its turn semaphore and the
    shared transport stays up, while a runtime-backed ``AcpSessionHandle`` is
    terminated by its ``destroy()`` and the write then fails -- which
    ``_orphan_reject_done`` reports as the unanswered request it is, the same
    end state the caller's own skipped ``reject_tool`` would have left behind,
    now visible in the log. The SEL row for the decision is already written --
    every caller audits before this await.
    """
    if cause == DENY_CAUSE_TURN_ENDED:
        return ""  # no turn goes on to read it, and the reject must not wait for a steer
    cause = told_cause(reason, cause)  # the redactor below drops a HostSaid's
    safe_reason, _ = redact_exfiltration_urls(reason or "")
    safe_reason, _ = redact_credentials(safe_reason)
    title = title or str(getattr(event, "title", "") or "") or "unnamed tool call"
    try:
        return await steer_refusal_notice(
            provider, title, safe_reason, cause=cause, reason_sent=reason_sent
        )
    except asyncio.CancelledError:
        # No reason where the caller sends none: a person's Reject stays theirs.
        reject_kwargs = host_reject_kwargs(event, reason, cause=cause) if reason_sent else {}
        reject = asyncio.ensure_future(provider.reject_tool(event.request_id, **reject_kwargs))
        _orphan_rejects.add(reject)
        reject.add_done_callback(_orphan_reject_done)
        raise


def _orphan_reject_done(task: asyncio.Task[Any]) -> None:
    """Retire an orphan reject and RETRIEVE its outcome.

    ``_steer_host_deny`` re-raises without awaiting this task; if the caller then
    tears the transport down, the write fails after nobody is awaiting it.
    Reading the exception here is what keeps
    asyncio from reporting a bare "Task exception was never retrieved" at GC
    instead of the real signal -- that a permission request went unanswered.
    """
    _orphan_rejects.discard(task)
    if task.cancelled():
        logger.debug("orphan reject_tool cancelled before it reached the wire")
        return
    exc = task.exception()
    if exc is not None:
        logger.warning(
            "orphan reject_tool failed; the permission request may be unanswered: %r", exc
        )


def _body_field_link_origin() -> str:
    """The dashboard origin a size refusal links to, or ``""``. Blocking; never raises.

    The Slack->dashboard links' origin (``dashboard.urls.configured_link_origin``).
    No click token: the refusal reaches the model and may be relayed to a shared
    channel.
    """
    from kiro_crew.dashboard.urls import configured_link_origin

    return configured_link_origin()


def tool_input_screen(
    event: Any,
    hooks: HookManager | None,
    normalized: str,
    judged_title: str,
    _denied_regexes: list[str] | None,
    waived: "frozenset[str]" = frozenset(),
) -> tuple[str, str, str, str] | None:
    """The title and tool-input tiers of a permission request: ``(kind, reason, matched, tier)``.

    The one screen :func:`_resolve_permission` runs on every chat turn's request,
    and :func:`kiro_crew.kas_workflows.policy.step_input_denial` runs on a workflow
    step's, so the two cannot drift. Blocking (regex and path resolution): call it
    off the event loop. ``None`` when nothing refuses the call. *waived* are the
    deny-rule keys a cron job's owner allowed for it, already filtered by
    :func:`~kiro_crew.security.deny_waiver.waivable_keys`.
    """
    # Defense-in-depth: the title AND every string in event.tool_input go through
    # the same three predicates. The title usually carries the full path/command
    # (kiro-cli convention), but tool_input may contain additional arguments or
    # the actual path when the title is a generic tool name (e.g. "Read", "Bash").
    # An edit diff with lines masked for display is judged as it was before the masks.
    _tool_input = getattr(event, "tool_input_scan", "") or event.tool_input or ""
    # A file EDIT's tool_input is the document being written, not a command
    # line; its gate is the target path (see _edit_target_denial). The reroute is
    # taken only on TRUSTED provenance, never on the payload's own word:
    # ``tool_kind`` on a permission frame is the agent-influenced ``kind`` the
    # payload carries (display/telemetry metadata -- see _dispatch), so a shell
    # call could forge ``kind="edit"`` to skip the command scan. What the client
    # itself established from the preceding tool_call frame is ``shell_classified``
    # (the shell cache hit) with ``is_shell`` False, and ``raw_params_trusted`` (the
    # params came from that same cache, not an inline fallback). A frame missing
    # any of those has no proven target to judge and keeps the document scan as
    # the fail-closed fallback. Once rerouted, the target set is the params'
    # paths plus ``event.diff_path`` (the content block's path the client
    # cached), and an empty set is denied -- see _edit_target_denial.
    _edit_params = (
        event.raw_tool_params
        if (
            event.tool_kind == _EDIT_TOOL_KIND
            and event.shell_classified
            and not event.is_shell
            and event.raw_params_trusted
            and isinstance(event.raw_tool_params, dict)
        )
        else None
    )
    # Target-gating and document-scan suppression are SEPARATE decisions. A
    # diff content block is write-plane evidence on its own — ``diff_path`` is
    # the client's own cache from the preceding tool_call frame, not the
    # agent-influenced ``kind`` — so the target denial also runs for a
    # kindless or mislabelled non-shell call that carries one (strictly
    # tightening: that call keeps its document scan below AND gains the
    # target gate). Suppressing the document scan stays keyed on the fully
    # trusted edit reroute (``_edit_params is not None``) alone.
    #
    # A DELETE (KAS ``delete_file``, ACP kind ``delete``) is on the write plane
    # too -- the file is gone -- and carries no document body, so it gains the
    # target gate under the same trusted-provenance conditions as an edit and
    # keeps its scan. Same predicate the hook tier and governance route on
    # (``tool_paths.is_edit_call`` / ``WRITE_PLANE_KINDS``), so the three cannot
    # disagree on which kinds a config-protecting hard deny applies to.
    _trusted_delete = (
        isinstance(event.tool_kind, str)
        and event.tool_kind in _WRITE_PLANE_KINDS
        and event.tool_kind != _EDIT_TOOL_KIND
        and event.shell_classified
        and not event.is_shell
        and event.raw_params_trusted
        and isinstance(event.raw_tool_params, dict)
    )
    _edit_target_gated = (
        _edit_params is not None or _trusted_delete or bool(event.diff_path and not event.is_shell)
    )
    # The params the target gate judges: an edit's (rerouted) or a trusted
    # delete's; a diff-only route passes None and is judged by ``diff_path``.
    _gated_params = (
        _edit_params
        if _edit_params is not None
        else (event.raw_tool_params if _trusted_delete else None)
    )
    # Every OTHER non-shell tool with client-established provenance gets a
    # FIELD-SCOPED scan: the same three predicates, over every string in the
    # trusted params except a document body (``platform.tool_paths.
    # DOCUMENT_BODY_KEYS`` -- ``content``, ``fileText``, ``newStr``, ...). A body
    # is prose or source, and reading it as a shell command line refused a write
    # that merely QUOTED ``rm -rf /`` or named a credential path. Provenance is
    # the client's, never the payload's: ``shell_classified`` with ``is_shell``
    # False (the shell cache the preceding tool_call frame populated -- a shell
    # tool keeps the full scan, for it ``command`` IS what executes),
    # ``raw_params_trusted`` (params from that same cache, so the strings judged
    # are the ones that execute), and ``mcp_identity_trusted`` (the tool_name /
    # server caches HIT, so the tool is a resolved built-in or a resolved MCP
    # tool, not an unknown), and the resolved name must be a BUILT-IN document
    # writer (``platform.tool_paths.is_document_writing_tool``): an MCP tool can
    # execute whatever it calls ``content``, so its fields are all scanned. A frame
    # missing any of those attributes, or carrying it as false, is an UNKNOWN tool
    # and keeps the full document scan (fail closed). Every non-body string --
    # a ``command`` word, a path, a URL -- still reaches the scan, and a walk
    # that hits its work cap is denied as unverifiable.
    _scoped_params = (
        event.raw_tool_params
        if (
            _edit_params is None
            and getattr(event, "shell_classified", False)
            and not event.is_shell
            and getattr(event, "raw_params_trusted", False)
            and getattr(event, "mcp_identity_trusted", False)
            and is_document_writing_tool(
                getattr(event, "tool_name", ""), getattr(event, "mcp_server_name", "")
            )
            and isinstance(getattr(event, "raw_tool_params", None), dict)
        )
        else None
    )
    # A Kiro Crew MCP tool listed in ``platform.tool_paths.
    # MCP_DOCUMENT_BODY_FIELDS`` (``knowledge_add_document``'s ``content``, a
    # spawn brief, a cron prompt, a message for a person, ...)
    # stores that field as document text, so the field skips the command-text
    # rules -- the deny list and the argv floor -- that read a page mentioning a
    # product subcommand as an attempt to run it. The body keeps the size
    # ceiling and the path tier; every other argument keeps the full scan. The
    # params and identity bar match the built-in scoping above, and the identity is the
    # cached server AND tool, so a same-named tool on another server, or a frame
    # whose identity did not come from the caches, keeps the full scan.
    #
    # Unlike the built-in scoping, ``shell_classified`` is not required: the
    # trusted cached server+tool pair (adapter-written ``_meta``, never the
    # payload) already names exactly what runs. kiro-cli's MCP ``tool_call``
    # frame carries no ``kind`` (only its later updates do), so the shell cache
    # is empty for a real kiro-cli MCP call. A frame that does report a shell
    # kind still sets ``is_shell`` and is refused the exemption.
    _body_field_server = getattr(event, "mcp_server_name", "") or ""
    _body_field_tool = getattr(event, "tool_name", "") or ""
    _trusted_mcp_params: dict | None = None
    if (
        getattr(event, "raw_params_trusted", False)
        and getattr(event, "mcp_identity_trusted", False)
        and isinstance(getattr(event, "raw_tool_params", None), dict)
    ):
        from kiro_crew.agent_sdk import mcp_call_arguments

        _trusted_mcp_params = mcp_call_arguments(event, _body_field_server, _body_field_tool)
    _mcp_body_keys = (
        mcp_document_body_keys(
            _body_field_tool,
            _body_field_server,
            event.raw_tool_params,
        )
        if (
            _edit_params is None
            and _scoped_params is None
            and not getattr(event, "is_shell", False)
            and getattr(event, "raw_params_trusted", False)
            and getattr(event, "mcp_identity_trusted", False)
            and isinstance(getattr(event, "raw_tool_params", None), dict)
        )
        else frozenset()
    )
    # A third-party MCP tool's message-body fields (``security.mcp_body_fields``:
    # the reviewed defaults plus the rows the dashboard owner allowed). Same
    # identity and params bar as the Kiro Crew rows above, and only for a call no
    # Kiro Crew row covers and no Kiro Crew server makes: a ``kirocrew-*`` tool's
    # unlisted field (a cron script job's ``message``) keeps the full scan and is
    # never offered as a row. The rows are resolved in ``_scan_off_loop`` because the
    # owner's are read from disk. A body field joins the Kiro Crew bodies in the one
    # ``command_rules=False`` scan (256 KiB ceiling and the path tier), so it never
    # reaches the shell matcher or the deny-rule list.
    _body_field_params: dict | None = (
        _trusted_mcp_params
        if (
            _edit_params is None
            and _scoped_params is None
            and not _mcp_body_keys
            and _body_field_server
            and not is_kirocrew_server(_body_field_server)
            and _body_field_tool
            and not getattr(event, "is_shell", False)
            and _trusted_mcp_params is not None
        )
        else None
    )
    # A proven web fetch (``proven_fetch_url``) is split by KEY the same way: the
    # string under its ``url``, and under a field a captured frame of that tool
    # vets (``platform.tool_paths.FETCH_PATH_FREE_FIELDS``), is never opened as a
    # file, so it skips the path tier alone and keeps the size ceiling and the bash
    # and deny tiers. Every other argument, and a mapping or list under such a key,
    # keeps the full scan; any frame outside that proof keeps today's scan.
    _exempt_url = proven_fetch_url(event)
    _fetch_keys = (
        frozenset({"url"}) | FETCH_PATH_FREE_FIELDS.get(event.harness_tool_id, frozenset())
        if _exempt_url and not getattr(event, "is_shell", False)
        else frozenset()
    )
    _scoped_truncated = False
    _body_strings: list[str] = []
    _path_free_strings: list[str] = []
    if _edit_params is not None:
        _input_strings: list[str] = []
    elif _scoped_params is not None:
        _scoped_strings = command_shaped_strings(_scoped_params)
        _scoped_truncated = _scoped_strings.truncated
        _input_strings = list(_scoped_strings)
    elif _mcp_body_keys and isinstance(event.raw_tool_params, dict):
        _rest_params, _body_strings = split_document_bodies(event.raw_tool_params, _mcp_body_keys)
        _scoped_strings = command_shaped_strings(_rest_params, body_keys=frozenset())
        _scoped_truncated = _scoped_strings.truncated
        _input_strings = list(_scoped_strings)
    elif _fetch_keys and isinstance(event.raw_tool_params, dict):
        _rest_params, _path_free_strings = split_document_bodies(event.raw_tool_params, _fetch_keys)
        _scoped_strings = command_shaped_strings(_rest_params, body_keys=frozenset())
        _scoped_truncated = _scoped_strings.truncated
        _input_strings = list(_scoped_strings)
    else:
        # A rendered edit diff over the scan ceiling is judged by the strings
        # its arguments held, but only for a call the client itself classified
        # as not a shell command (the shell cache the tool_call frame filled):
        # for any other call the text may be what runs, and stays one string.
        _input_strings = (
            _extract_tool_input_strings(
                _tool_input,
                split_oversize_diff=bool(getattr(event, "shell_classified", False))
                and not event.is_shell,
            )
            if _tool_input
            else []
        )

    # The always-on root/home rm floor has no override, so it judges shell command
    # lines only: a document body (``content``, ``text``, ...) of a Kiro Crew
    # server's own tool (``artifact_save``), called with params and identity the
    # client established, is prose that may quote ``rm -rf /``. A third-party MCP
    # tool may execute what it calls ``content``, so it keeps the floor, and so
    # does a body value the call also passes in another field. Every other tier,
    # the rows included, still reads it.
    _prose_strings: frozenset[str] = frozenset()
    if (
        is_kirocrew_server(_body_field_server)
        and not getattr(event, "is_shell", False)
        and getattr(event, "raw_params_trusted", False)
        and getattr(event, "mcp_identity_trusted", False)
    ):
        # the call's own arguments, unwrapped from a ``{tool_id, arguments}`` envelope
        _params = (
            _trusted_mcp_params if isinstance(_trusted_mcp_params, dict) else event.raw_tool_params
        )
        if isinstance(_params, dict):
            _rest, _bodies = split_document_bodies(_params, DOCUMENT_BODY_KEYS)
            _other = set(command_shaped_strings(_rest, body_keys=frozenset()))
            _prose_strings = frozenset(body for body in _bodies if body not in _other)

    # A remote workspace runs the command under its guest's ``sh``, whatever this
    # gateway runs. Only ``build_permission_event`` tags a call as that guest's,
    # and only a placed call is that guest's alone (``_posix_shell_only``).
    from kiro_crew.platform.guest_paths import guest_posix_shell, guest_root

    _posix_shell = guest_root(getattr(event, "raw_tool_params", None)) is not None
    _posix_shell_only = guest_posix_shell(getattr(event, "raw_tool_params", None))

    def _scan_off_loop() -> tuple[str, str, str, str] | None:
        # One worker hop for the title and the whole tool_input loop. Both are
        # regex-heavy over agent-supplied text; on the event loop a ~9 KB shell
        # title held the loop past the 25 s stall watchdog and took the gateway
        # down (an inline title tier with only the tool_input
        # tier offloaded leaves exactly that crash path open).
        # ``re`` HOLDS the GIL for one match call, so the hop does not keep the
        # loop live inside a single scan -- the linear patterns and the size
        # ceiling do that; what the hop buys is the realpath I/O inside
        # ``is_sensitive_path`` (which does release the GIL) and yields between
        # the strings. Title first, so a request denied on its title
        # reports the title-tier reason and mechanism exactly as before.
        title_hit = _title_denial(
            judged_title,
            _denied_regexes,
            exempt_command=_path_tier_exempt(event),
            exempt_url=_exempt_url,
            identity_exempt=title_is_trusted_mcp_identity(
                _normalize_tool_name(normalized),
                getattr(event, "mcp_server_name", "") or "",
                getattr(event, "tool_name", "") or "",
                mcp_identity_trusted=bool(getattr(event, "mcp_identity_trusted", False)),
            ),
            bash_subject=(
                _normalize_tool_name(judged_title) if judged_title != normalized else None
            ),
            waived=waived,
            posix_shell=_posix_shell,
            posix_shell_only=_posix_shell_only,
        )
        if title_hit is not None:
            return (title_hit[0], title_hit[1], judged_title, "always_deny")
        if judged_title != normalized and hooks is not None:
            # The operator's own regexes judge the title as SENT when it was
            # rebuilt, as ``hooks.on_tool_call`` does and through the same
            # floor-free tier, whole string and per segment: a rule written
            # against the cut text kiro-cli displayed keeps firing, including one
            # anchored to a single chained command, and no shipped rule sees that
            # text. Without a HookManager no operator rule is known.
            operator_regexes = hooks.operator_denied_regexes()
            if operator_regexes:
                shown_reason = is_denied_synthesized_target(
                    normalized,
                    operator_regexes,
                    segments=True,
                    waived=waived,
                    posix_shell_only=_posix_shell_only,
                )
                if shown_reason:
                    return ("regex", shown_reason, normalized, "always_deny")
        if _edit_target_gated:
            edit_hit = _edit_target_denial(_gated_params, event.diff_path, event.tool_kind)
            if edit_hit is not None:
                return (*edit_hit, "always_deny_input")
        input_strings, scoped_truncated = _input_strings, _scoped_truncated
        body_strings = _body_strings
        field_bodies: dict[str, str] = {}
        # What a size refusal names a field from: the params left after the listed
        # body fields are split out, so it never names a field already allowed.
        size_params: dict | None = _body_field_params
        if _body_field_params is not None:
            field_keys = body_field_keys(_body_field_tool, _body_field_server)
            if field_keys:
                # A field is a top-level name; only a string there is a body.
                field_bodies = {
                    k: v
                    for k, v in _body_field_params.items()
                    if k in field_keys and isinstance(v, str)
                }
                rest = {k: v for k, v in _body_field_params.items() if k not in field_bodies}
                body_strings = list(field_bodies.values())
                size_params = rest
                field_rest = command_shaped_strings(rest, body_keys=frozenset())
                scoped_truncated = field_rest.truncated
                input_strings = list(field_rest)
        if scoped_truncated:
            # The field-scoped walk could not finish, so the strings it did
            # collect are not the whole payload: refuse rather than scan a part.
            return (
                "oversize",
                "Blocked: tool arguments too large to security-scan (deny-by-default)",
                "",
                "always_deny_input",
            )
        if input_strings:
            input_hit = _first_tool_input_denial(
                input_strings,
                _denied_regexes,
                exempt_command=_path_tier_exempt(event),
                prose=_prose_strings,
                waived=waived,
                posix_shell=_posix_shell,
                posix_shell_only=_posix_shell_only,
            )
            if input_hit is not None:
                if input_hit[0] == "oversize" and size_params is not None:
                    input_hit = _named_size_refusal(input_hit, size_params)
                return (*input_hit, "always_deny_input")
        if _path_free_strings:
            fetch_hit = _first_tool_input_denial(
                _path_free_strings, _denied_regexes, path_rule=False, waived=waived
            )
            if fetch_hit is not None:
                return (*fetch_hit, "always_deny_input")
        if body_strings:
            # Every MCP document or message body, Kiro Crew's and a listed
            # third-party field alike: the size ceiling and the path tier only.
            body_hit = _first_tool_input_denial(body_strings, _denied_regexes, command_rules=False)
            if body_hit is not None:
                return (*body_hit, "always_deny_input")
        if field_bodies:
            field_refusal = body_field_match_refusal(
                field_bodies,
                _body_field_server,
                _body_field_tool,
                _MAX_SCANNABLE_TOOL_INPUT_CHARS,
            )
            if field_refusal is not None:
                return ("body_field", field_refusal, "", "always_deny_input")
        return None

    def _named_size_refusal(hit: tuple[str, str, str], params: dict) -> tuple[str, str, str]:
        # A trusted MCP call refused for one top-level field's size: name the tool
        # and field, and remember the refusal so the dashboard owner can allow that
        # exact row (``security.mcp_body_fields.named_size_refusal``).
        reason = named_size_refusal(
            params,
            _body_field_server,
            _body_field_tool,
            _MAX_SCANNABLE_TOOL_INPUT_CHARS,
            dashboard_origin=_body_field_link_origin(),
        )
        return hit if reason is None else (hit[0], reason, hit[2])

    def _bounded_scan_off_loop() -> tuple[str, str, str, str] | None:
        # Every path check of this one call shares one resolver wait budget. An
        # off-loop thread has no wait allowance, so without it a call naming many slow
        # mounts holds this worker for a budget plus grace per path. A spent budget
        # refuses the next path as unverifiable, which denies the call. The host-stamped
        # ``$KIROCREW_SCRATCH`` is bound here as ``HookManager.judge`` binds it.
        binding = getattr(event, "scratch_binding", "") or ""
        with bounded_judgment():
            if not binding:
                return _scan_off_loop()
            from kiro_crew.security.self_kill_scratch_var import bound_scratch

            with bound_scratch(binding):
                return _scan_off_loop()

    return _bounded_scan_off_loop()


class _ReadsAwareGate:
    """A hook gate that adds ``trust_reads`` when *reads* holds as it judges a call."""

    def __init__(self, hooks: Any, reads: Callable[[], bool]) -> None:
        self._hooks = hooks
        self._reads = reads

    def on_tool_call(self, title: str, **kwargs: Any) -> Any:
        if self._reads():
            kwargs["trust_reads"] = True
        return self._hooks.on_tool_call(title, **kwargs)


def _answer_for(
    policy: ToolApprovalPolicy, session_key: str, app: str, launch: RunLaunch | None
) -> Answer:
    """What answers for a run of *policy* under *session_key* now (``answering_mode``).

    A workflow step's run (*launch*) answers as the session that started its run lends it.
    Never an app's own turn (a job an app made is a job), a messaging channel's or a
    heartbeat's, which have their own rules, nor a turn whose policy approves nothing.
    """
    from kiro_crew.dashboard import answering_mode
    from kiro_crew.messaging.link import is_channel_session_key
    from kiro_crew.session_parts.policy import HEARTBEAT_KEY

    if policy not in (ToolApprovalPolicy.AUTO_APPROVE, ToolApprovalPolicy.HOOK_BASED):
        return answering_mode.NOTHING
    asked = session_key if launch is None else launch.lender
    if asked is None or asked == HEARTBEAT_KEY or is_channel_session_key(asked):
        return answering_mode.NOTHING
    if app and not asked.startswith("cron:"):
        return answering_mode.NOTHING
    if launch is not None:
        return answering_mode.of_session(launch.state, asked, started=launch.follows_now)
    if not asked.startswith("cron:"):
        asked = ""  # no chat's own turn runs here, so a chat's key lends none of its Trust
    return answering_mode.of_session(None, asked)


#: Why a call whose card stays open is refused for now.
WAITING_FOR_APPROVAL = "waiting for approval"


async def _ask_person(
    provider: Any,
    event: LLMEvent,
    on_tool_approval: Callable[[LLMEvent], Awaitable[bool]],
    held: list[str],
    late: LateApprovals | None,
) -> PersonsAnswer:
    """The caller's approver's answer to *event*, told the limits it is *held* under; by way
    of the turn's open cards when it keeps any (*late*)."""
    from contextlib import nullcontext

    from kiro_crew import mate_held_rules
    from kiro_crew.tool_permission import Answer, asked_for

    async def _asked() -> Answer:
        with (
            approval_expiry_watch() as host_causes,
            persons_yes_watch() as by_person,
            mate_held_rules.held_call(held) if held else nullcontext(),
        ):
            approved = bool(await on_tool_approval(event))
        return Answer(
            approved=approved,
            expired=not approved and DENY_CAUSE_APPROVAL_TIMEOUT in host_causes,
            by_host=not approved and bool(host_causes),
            cause=host_causes[0] if host_causes and not approved else "",
            why=host_causes.why,
            by_person=approved and by_person(),
        )

    if late is None:
        return await _asked()
    kind = asked_for("card", *sorted(held))
    return await late.ask(event, provider, kind, _asked, lambda one: one.approved)


async def _resolve_permission(
    provider: LLMProvider,
    event: LLMEvent,
    policy: ToolApprovalPolicy,
    hooks: HookManager | None,
    on_tool_approval: Callable[[LLMEvent], Awaitable[bool]] | None = None,
    session_key: str = "",
    agent: str = "",
    app: str = "",
    app_run: tuple[str, str] = ("", ""),
    on_decision: Callable[[str, str, str, str], None] | None = None,
    spec_floor: Callable[[LLMEvent], Awaitable[tuple[str, bool] | None]] | None = None,
    also_agent: str = "",
    turn_floor: Callable[[LLMEvent], Awaitable[tuple[str, str] | None]] | None = None,
    turn_withdrawal: Callable[[], tuple[str, str] | None] | None = None,
    turn_approval_answered: Callable[[bool], bool] | None = None,
    deny_waivers: frozenset[str] = frozenset(),
    trust_reads: Callable[[], bool] | None = None,
    late: LateApprovals | None = None,
    auto_holds: Callable[[], bool] | None = None,
) -> bool:
    """Resolve a tool permission request. Returns True if approved.

    *late*, when given, keeps the turn's open cards: a call nobody answers soon is
    refused for now with the reason :data:`WAITING_FOR_APPROVAL`, and its card stays open.

    *trust_reads*, when given, is asked once per request: True hands the hook gate
    ``trust_reads``, the Reads approval mode's one extra read-only proof (Kiro
    Crew's own read-only tools), as a dashboard chat on Reads does. A scheduled
    job on Reads passes it.

    *auto_holds*, when given, is asked once per ``AUTO_APPROVE`` request of a turn
    with an approver: False judges that call as ``HOOK_BASED``, so a grant that ends
    mid-turn leaves the hook gate's approvals and asks for the rest.

    *deny_waivers*, when given, are deny-rule refusal keys the turn's owner allowed
    (a cron job's allowed rules, ``dashboard.cron_deny_allow``). A sub-agent's
    request gets none. Each request drops every key a governance pin or the
    companion overlay holds, then hands the rest to every deny tier, the hook gate
    and the transport floor, which audit each waiver used or refuse.

    *turn_floor*, when given, is asked first of all (after a reject-all policy): the
    turn's own limits on what it may call (an app's pooled task: its allowlist and
    budget, ``apps/agent_turn_limits.py``, and an unattended task's work-dir rule,
    ``apps/agent_turn_unattended.py``). A
    ``(reason, mechanism)`` it returns refuses the call under that ``mechanism``, as
    surface policy, before any other check runs. It only ever refuses.

    *turn_withdrawal*, when given, is the turn's own authorization ending between that
    floor and the approval (an unattended task's grant can end while the gate judges the
    call). It is read right before the approval is sent and, on a provider whose type
    takes ``withdraw_if``, again by the transport under its write lock; a ``(reason, mechanism)`` it returns refuses the call as the floor does. It is
    cheap and never raises. *turn_approval_answered*, when given, is called with
    whether that approval was sent, once the transport answered it; it never raises. True
    says the turn already wrote the audit row of that approval, so none is added here.

    *also_agent*, when given, is a second name the hook gate judges the call under,
    beside *agent*, and the stricter verdict holds: a deny under either name denies,
    and a call is approved without asking only when both names approve it. An app's
    turn for a Bot of its own passes the agent the session runs here, since the app
    chose the Bot's name (``apps/app_members_sdk.py``).

    *spec_floor*, when given, is asked first (after a reject-all policy): the
    agent spec's own PreToolUse hooks on a backend that never runs them. A
    ``(reason, policy_refused)`` it returns refuses the call under ``mechanism``
    ``"spec_hook"``, or ``"spec_hook_refused"`` when *policy_refused* says a
    policy refused to run the blocking hook, so it never ran. Either, like a
    governance deny, says nothing about the job: under its own harness the hook
    refuses the call with no gate decision at all.

    *on_decision*, when given, receives ``(outcome, mechanism, reason, tier)`` for the
    single decision this call makes (``tier`` is the hook gate tier that refused,
    the row's ``rule_id``, or ``""``) — the same values that reach the SEL audit
    row (``reason`` is the row's ``error``: the refusal text naming the rule that
    matched, empty for an approval).
    ``mechanism`` is one of ``"always_deny"`` / ``"always_deny_input"`` (the
    unconditional checks), ``"always_deny_hook"`` (a HookManager security deny),
    ``"policy_deny"`` (the governance ceiling, whether reached through the hook
    gate or through a regex-tier rule that only a governance PIN put back into
    the effective set), ``"always_deny_transport"`` (the transport's security
    floor refused an approval), ``"batch_write_guard"`` (the batch write guard
    deferred an approval to the next step), ``"spec_hook"`` (the agent spec's
    own PreToolUse hook blocked the call), ``"spec_hook_refused"`` (a policy
    refused to run that hook), or ``""`` for an approval, an
    interactive rejection or an approval prompt that expired unanswered.
    The ``always_deny`` prefix is therefore what marks a refusal as "the attempt
    itself was the problem"; everything else describes policy state or an absent
    approver. Note that the same regex match can land under either label — what
    decides it is whether the rule survives without its pin.
    """
    # Never a sub-agent's call: the owner allowed the rule for the job's own agent.
    from kiro_crew.dashboard import answering_mode
    from kiro_crew.dashboard.deny_override import (
        call_may_override,
        client_accepts_deny_waivers,
        request_is_agents_own,
        request_waivers,
    )
    from kiro_crew.dashboard.workflow_step_mode import current_launch
    from kiro_crew.hooks import TOOL_AUTO_APPROVE, TOOL_DENY
    from kiro_crew.sel import sel
    from kiro_crew.wrapper_chain import effective_agent

    # Before anything reads the mode of the scheduled job behind the turn, or of the job
    # that started the workflow run whose step this is.
    _launch = current_launch()
    if _launch is None:
        await answering_mode.refresh_job(session_key)
    else:
        await answering_mode.refresh_job(_launch.lender or "", _launch.state)

    # Only with an approver: ``HOOK_BASED`` without one approves what the gate allows.
    if (
        policy == ToolApprovalPolicy.AUTO_APPROVE
        and auto_holds is not None
        and on_tool_approval is not None
        and not auto_holds()
    ):
        policy = ToolApprovalPolicy.HOOK_BASED

    _waived = (
        await asyncio.to_thread(request_waivers, deny_waivers)
        if deny_waivers and request_is_agents_own(event)
        else frozenset()
    )
    # A mode reaches a run nobody watches as it reaches a chat, a sub-agent's call
    # included: no deny rule it passes there refuses here, where no card could ask. A
    # workflow step under its chat's Trust also passes what the owner already allowed there.
    _answer = _answer_for(policy, session_key, app or app_run[0], _launch)
    if _answer.mode and call_may_override(event) and client_accepts_deny_waivers(provider):
        _waived |= await asyncio.to_thread(_answer.waivers)
    _waiver_kwargs: dict[str, Any] = {"deny_waivers": _waived} if _waived else {}

    def _log(outcome: str, *, audited: bool = False, **extra):
        # Single funnel for every decision path, so the sink cannot miss one.
        if on_decision is not None:
            _meta = extra.get("metadata") or {}
            try:
                on_decision(
                    outcome,
                    str(_meta.get("mechanism") or ""),
                    str(extra.get("error") or ""),
                    str(_meta.get("rule_id") or ""),
                )
            except Exception:
                logger.debug("on_decision sink failed", exc_info=True)
        if audited:
            return
        sel().log_tool_invocation(
            session_key=session_key,
            agent=agent,
            tool_name=event.title,
            tool_kind=event.tool_kind,
            outcome=outcome,
            request_id=event.request_id,
            **extra,
        )

    def _log_send_refused() -> None:
        # ``approve_tool`` answers both the batch write guard and the security
        # floor with False; only the floor is a security block.
        from kiro_crew.agent_sdk import (
            batch_guard_refusal_outcome,
            take_batch_guard_refusal,
            take_floor_refusal,
        )

        reason = take_batch_guard_refusal(provider, event.request_id)
        if reason is None:
            # The floor's own rule, so the row and an unattended caller's tally can
            # say which rule refused the call, and tell a resolver stall from a match.
            try:
                floor_reason = take_floor_refusal(provider, event.request_id) or ""
            except Exception:
                # A provider that cannot read the reason still gets its audit row.
                floor_reason = ""
            _log(
                OUTCOME_REJECTED_TRANSPORT_FLOOR,
                error=floor_reason,
                metadata={"mechanism": "always_deny_transport"},
            )
            return
        outcome, metadata = batch_guard_refusal_outcome(reason)
        _log(outcome, metadata=metadata)

    # Audit FIRST, before any wire I/O for this decision, at every deny below:
    # the steer and the rejection both await the ACP pipe, and a backend that
    # stops reading stdin blocks those awaits until the turn deadline cancels
    # this coroutine -- an SEL write sequenced after them never runs (see
    # test_deny_audit_first for the chat runner's statement of the same rule).
    # The audit raises: a decision whose SEL row cannot be written is not
    # answered on the wire at all (backend-security-controls), so a deny never
    # proceeds unaudited. The caller's own deadline bounds the unanswered
    # request.
    if policy == ToolApprovalPolicy.REJECT_ALL:
        _log("rejected", metadata={"reason": "reject_all_policy"})
        _why = "this surface runs under a reject-all tool policy"
        reject_kwargs = host_reject_kwargs(event, _why, cause=DENY_CAUSE_SURFACE_POLICY)
        await _steer_host_deny(
            provider, event, _why, cause=DENY_CAUSE_SURFACE_POLICY, reason_sent=bool(reject_kwargs)
        )
        await provider.reject_tool(event.request_id, **reject_kwargs)
        return False

    if turn_floor is not None:
        floor_refusal = await turn_floor(event)
        if floor_refusal is not None:
            floor_reason, floor_mechanism = floor_refusal
            _log("denied", error=floor_reason, metadata={"mechanism": floor_mechanism})
            reject_kwargs = host_reject_kwargs(event, floor_reason, cause=DENY_CAUSE_SURFACE_POLICY)
            await _steer_host_deny(
                provider,
                event,
                floor_reason,
                cause=DENY_CAUSE_SURFACE_POLICY,
                reason_sent=bool(reject_kwargs),
            )
            await provider.reject_tool(event.request_id, **reject_kwargs)
            return False

    def _turn_recorded(sent: bool) -> bool:
        """Tell the turn how the send ended; True when it already wrote this approval's row."""
        return turn_approval_answered is not None and turn_approval_answered(sent)

    async def _approve(outcome: str = "auto_approved", **approved: Any) -> bool:
        """Send the approval and audit it; True once sent. Refused if the turn withdraws it.

        A withdrawn approval writes nothing (the transport puts the request back), so it
        is refused here: audited first, steered and rejected.
        """
        ended = turn_withdrawal() if turn_withdrawal is not None else None
        if ended is None:
            guard: dict[str, Any] = {}
            if turn_withdrawal is not None and getattr(
                type(provider), "approval_withdrawable", False
            ):
                guard["withdraw_if"] = lambda: turn_withdrawal() is not None
            if _waived and client_accepts_deny_waivers(provider):
                guard["deny_waivers"] = _waived
            try:
                approval_sent = await provider.approve_tool(event.request_id, **guard)
                if approval_sent is not False:
                    _log(outcome, audited=_turn_recorded(True), **approved)
                    if late is not None:
                        late.note_approved(event, provider)
                else:
                    _turn_recorded(False)
                    _log_send_refused()
                return approval_sent is not False
            except permission_floor.ApprovalWithdrawn:
                ended = (turn_withdrawal() if turn_withdrawal is not None else None) or (
                    "this turn's authorization ended before the call was approved",
                    "turn_withdrawn",
                )
        reason, mechanism = ended
        _log("denied", error=reason, metadata={"mechanism": mechanism})
        reject_kwargs = host_reject_kwargs(event, reason, cause=DENY_CAUSE_SURFACE_POLICY)
        await _steer_host_deny(
            provider,
            event,
            reason,
            cause=DENY_CAUSE_SURFACE_POLICY,
            reason_sent=bool(reject_kwargs),
        )
        await provider.reject_tool(event.request_id, **reject_kwargs)
        return False

    if spec_floor is not None:
        spec_refusal = await spec_floor(event)
        if spec_refusal is not None:
            spec_reason, policy_refused = spec_refusal
            spec_mechanism = "spec_hook_refused" if policy_refused else "spec_hook"
            _log("denied", error=spec_reason, metadata={"mechanism": spec_mechanism})
            reject_kwargs = host_reject_kwargs(event, spec_reason, cause=DENY_CAUSE_POLICY)
            await _steer_host_deny(
                provider,
                event,
                spec_reason,
                cause=DENY_CAUSE_POLICY,
                reason_sent=bool(reject_kwargs),
            )
            await provider.reject_tool(event.request_id, **reject_kwargs)
            return False

    # ── Always-enforced deny checks (regardless of approval policy) ──
    # These run even for AUTO_APPROVE callers (workflows, crons, etc.)
    # to ensure BUILTIN_DENY_PATTERNS and sensitive-path protection cannot
    # be bypassed by callers that skip HookManager wiring.
    # The empty-title guard, the deny-regex/bash tiers and the reported title
    # all read the RAW title, exactly as the hook side does: its deny tier runs
    # over BOTH ``GateFacts.normalized`` AND the raw ``call.title``
    # (``deny_targets``), and a deny rule such as ``^Running: ...`` is written
    # against the prefixed title, so stripping it here would stop that rule
    # matching and let a denied tool through. Only the IDENTITY exemption below
    # reads the normalized title, matching ``GateFacts.exempt_identity`` (which
    # uses ``self.normalized``): that is the one check the two sides must agree
    # on -- ``Running: @server/tool`` and ``@server/tool`` name the same
    # verified identity, so both must be exempt.
    normalized = event.title or ""
    if not normalized:
        _log("denied", error="Blocked: missing tool title", metadata={"mechanism": "always_deny"})
        _why = "the tool call carried no title"
        reject_kwargs = host_reject_kwargs(event, _why, cause=DENY_CAUSE_INVALID_NAME)
        await _steer_host_deny(
            provider, event, _why, cause=DENY_CAUSE_INVALID_NAME, reason_sent=bool(reject_kwargs)
        )
        await provider.reject_tool(event.request_id, **reject_kwargs)
        return False
    # The frame named an MCP server or tool Crew cannot read
    # (``mcp_identity_unreadable``; ``mcp_identity_unreadable_reason`` says which
    # check): not a call that names no tool but one whose exact per-tool deny
    # cannot be checked, so it is refused here on every surface -- the same as the
    # handle does before this tier -- and never judged by its title under an
    # empty identity.
    if getattr(event, "mcp_identity_unreadable", False):
        clause = unreadable_identity_clause(getattr(event, "mcp_identity_unreadable_reason", ""))
        _log(
            "denied",
            error=f"Blocked: MCP tool identity is unreadable ({clause})",
            metadata={"mechanism": "always_deny"},
        )
        reject_kwargs = host_reject_kwargs(event, clause, cause=DENY_CAUSE_UNREADABLE_IDENTITY)
        await _steer_host_deny(
            provider,
            event,
            clause,
            cause=DENY_CAUSE_UNREADABLE_IDENTITY,
            reason_sent=bool(reject_kwargs),
        )
        await provider.reject_tool(event.request_id, **reject_kwargs)
        return False
    # The title tier judges a shell title in kiro-cli's cut shape (a leading
    # slice of the recovered command plus ``...``) in its uncut form,
    # exactly as ``hooks.on_tool_call`` does (``untruncated_shell_title``); any
    # other title is judged verbatim.
    _shell_command = getattr(event, "shell_command", None)
    judged_title = untruncated_shell_title(
        normalized, _shell_command if isinstance(_shell_command, str) else None
    )
    # Honor the owner's Settings>Security state + governance pins on this surface
    # too (cron / Slack / workflow / heartbeat). Without threading the effective
    # set, is_denied() judges every catalog row here, which would block on every
    # non-dashboard surface a built-in rule the owner never turned on.
    # No HookManager (a workflow step, a self-review turn): the keystone read now,
    # so a rule the owner turned on still refuses; its own failure gives the pins.
    if hooks is not None:
        _denied_regexes = hooks.effective_denied_regexes()
    else:
        _denied_regexes = await asyncio.to_thread(effective_denied_regexes_from_config)

    def _regex_deny_mechanism(probe: str, unconditional: str) -> str:
        """Classify an already-decided regex-tier deny by its provenance.

        A governance pin re-adds a built-in rule the user disabled, so the SAME
        match can mean either "this host enforces this rule" or "policy
        currently overrides this host's opt-out". Only the former says anything
        about the tool being attempted; treating the latter as a security block
        durably auto-pauses a cron that a later policy loosening cannot revive,
        because clearing the pause never restores ``enabled``.

        Re-runs the match against the pin-free set — deny path only, so the
        common allow path pays nothing — and reports a match that survives ONLY
        with pins as policy state.
        """
        if hooks is None:
            return unconditional
        try:
            _unpinned = hooks.effective_denied_regexes(include_governance_pins=False)
        except Exception:
            # Classification must never change the deny itself. An unresolvable
            # opt-out state falls back to the unconditional label: over-counting
            # a block is recoverable by an operator, silently not counting one
            # restores the runaway this gate exists to catch.
            logger.debug("deny provenance unresolved; reporting unconditional", exc_info=True)
            return unconditional
        from kiro_crew.platform.guest_paths import guest_posix_shell, guest_root

        # Read the probe as the screen read it: a remote workspace's ``sh`` runs it.
        params = getattr(event, "raw_tool_params", None)
        if would_deny(
            probe,
            denied_regexes=_unpinned,
            posix_shell=guest_root(params) is not None,
            posix_shell_only=guest_posix_shell(params),
        ):
            return unconditional
        return "policy_deny"

    def _screen() -> tuple[str, str] | None:
        """The screen's refusal and its mechanism. One worker reads both: each judges the
        whole command, which takes long for a long one, and the loop serves every chat."""
        hit = tool_input_screen(event, hooks, normalized, judged_title, _denied_regexes, _waived)
        if hit is None:
            return None
        kind, reason, matched, tier = hit
        return reason, _regex_deny_mechanism(matched, tier) if kind == "regex" else tier

    _hit = await asyncio.to_thread(_screen)
    if _hit is not None:
        _reason, _mechanism = _hit
        _log("denied", error=_reason, metadata={"mechanism": _mechanism})
        reject_kwargs = host_reject_kwargs(event, _reason, cause=DENY_CAUSE_POLICY)
        await _steer_host_deny(
            provider, event, _reason, cause=DENY_CAUSE_POLICY, reason_sent=bool(reject_kwargs)
        )
        await provider.reject_tool(event.request_id, **reject_kwargs)
        return False

    if policy == ToolApprovalPolicy.READ_ONLY and event.deepseek_read_only_issue:
        # A DeepSeek Harness session whose launch did not prove stock dsh owns its
        # read tools: any plugin it composes may register a tool under a read name,
        # so no call is provable read-only and the turn is REJECT_ALL.
        _log("rejected", metadata={"reason": "read_only_policy_unproven_composition"})
        _why = (
            "this surface is read-only and the harness composes a plugin Kiro Crew "
            "cannot vouch for, so every tool call is refused"
        )
        reject_kwargs = host_reject_kwargs(event, _why, cause=DENY_CAUSE_SURFACE_POLICY)
        await _steer_host_deny(
            provider, event, _why, cause=DENY_CAUSE_SURFACE_POLICY, reason_sent=bool(reject_kwargs)
        )
        await provider.reject_tool(event.request_id, **reject_kwargs)
        return False

    if event.side_read_only_refusal:
        # A Strands Side Chat call that is not the harness's own proven file read.
        # Refused under any policy, before the gate: its shell classifier would
        # otherwise approve a read-only command, and a side chat runs no command.
        _log("rejected", metadata={"reason": "side_read_only_unproven_tool"})
        reject_kwargs = host_reject_kwargs(
            event, event.side_read_only_refusal, cause=DENY_CAUSE_SURFACE_POLICY
        )
        await _steer_host_deny(
            provider,
            event,
            event.side_read_only_refusal,
            cause=DENY_CAUSE_SURFACE_POLICY,
            reason_sent=bool(reject_kwargs),
        )
        await provider.reject_tool(event.request_id, **reject_kwargs)
        return False

    if policy == ToolApprovalPolicy.READ_ONLY and hooks is None:
        # Fail closed: READ_ONLY's classifier IS the hook gate. Without one
        # there is no way to prove a call read-only, so the policy degrades to
        # REJECT_ALL rather than to the caller-less auto-approve below.
        _log("rejected", metadata={"reason": "read_only_policy_no_hooks"})
        _why = (
            "this surface is read-only and has no hook gate to prove a call "
            "read-only, so every tool call is refused"
        )
        reject_kwargs = host_reject_kwargs(event, _why, cause=DENY_CAUSE_SURFACE_POLICY)
        await _steer_host_deny(
            provider, event, _why, cause=DENY_CAUSE_SURFACE_POLICY, reason_sent=bool(reject_kwargs)
        )
        await provider.reject_tool(event.request_id, **reject_kwargs)
        return False

    if policy == ToolApprovalPolicy.AUTO_APPROVE:
        reason = await asyncio.to_thread(
            permission_floor.refusal_for,
            event,
            session_key=session_key,
            agent=agent,
            app=app,
            security_only=False,
            **_waiver_kwargs,
        )
        if reason is not None:
            # The permission floor's verdict is a host deny on the call itself
            # (a TOOL_DENY from the shared gate, or the gate failing closed):
            # policy wording, audited first, steered before the wire.
            _log(
                "denied",
                error=reason,
                metadata={"mechanism": "policy_deny"},
            )
            reject_kwargs = host_reject_kwargs(event, reason, cause=DENY_CAUSE_POLICY)
            await _steer_host_deny(
                provider, event, reason, cause=DENY_CAUSE_POLICY, reason_sent=bool(reject_kwargs)
            )
            await provider.reject_tool(event.request_id, **reject_kwargs)
            return False

    # A moved Bot's limit its worker could not carry exactly (``mate_held_rules``):
    # no rung below approves a call it covers on its own; the caller's approver
    # is asked as a person's (``held_call``), and with none the call is refused.
    # A READ_ONLY turn has no approver, so a held read is refused there.
    # A call no rule may approve (``person_ask``: an organisation's ``ask`` on
    # a KAS web call, the AWS access tool, a Kiro Agent plan handoff) is held the
    # same way under every policy. YOLO, and a workflow step's chat's Trust, answer what
    # they answer in a chat.
    from kiro_crew import mate_held_rules, person_ask
    from kiro_crew.security import soft_confirm

    _bot_held = (
        await asyncio.to_thread(
            mate_held_rules.held_for, event, session_key=session_key, agent=agent
        )
        if policy
        in (
            ToolApprovalPolicy.AUTO_APPROVE,
            ToolApprovalPolicy.HOOK_BASED,
            ToolApprovalPolicy.READ_ONLY,
        )
        else []
    )
    # A cloud command that cannot be undone is not held here: this ladder serves
    # surfaces nobody drives (cron, task runner, headless runs), so their grants
    # answer it as before and it leaves an audit row, whichever rung approves it.
    _person_held = await person_ask.held_phrases(event)
    if _answer.mode:
        _bot_held = _answer.limits_left(_bot_held)
        _person_held = person_ask.held_past_trust(_person_held)
        person_ask.answered_by_mode(event, _answer.mode)
    await soft_confirm.audit_unattended(
        event,
        session_key=session_key,
        agent=agent,
        surface="headless" if on_tool_approval is None else "unattended",
    )
    _held = list(_bot_held) + _person_held

    if policy in (ToolApprovalPolicy.HOOK_BASED, ToolApprovalPolicy.READ_ONLY) and hooks:
        # Read by the gate worker itself, as it judges the call, so a Reads the
        # policy ended while the request waited is not carried in. Without a
        # predicate the gate is called exactly as before.
        gate: Any = hooks if trust_reads is None else _ReadsAwareGate(hooks, trust_reads)

        # A person can answer this request only when the caller passed an approver;
        # with none, the gate judges a Windows share read as before (approver_present).
        with approver_present(on_tool_approval is not None):
            tool_result = await run_in_tool_gate_pool(
                gate.on_tool_call,
                event.title,
                on_queue_timeout=hook_gate_busy,
                session_key=session_key,
                agent=agent,
                app=app,
                app_run=app_run,
                # The agent that serves the session, so a bound grant's launch is checked.
                served_agent=effective_agent(provider),
                **hook_gate_kwargs(event),
                **_waiver_kwargs,
                # READ_ONLY asks for the classifier's verdict alone: the gate skips
                # its grant tiers (`auto_approve_tools`, app-own-server), which vouch
                # for the caller rather than for the call's effect, so a grant that
                # shadows a read still lets the classifier approve the read and a
                # grant that shadows a write approves nothing. Under READ_ONLY the
                # provenance flag above is also what lets a host-known built-in
                # (``fs_read``) count as proven read-only. HOOK_BASED keeps the
                # grants — its approver is the card they skip.
                classifier_only=policy == ToolApprovalPolicy.READ_ONLY,
            )
        if also_agent and also_agent != agent and tool_result.action != TOOL_DENY:
            # The call's second name, judged the same way; the stricter verdict holds.
            with approver_present(on_tool_approval is not None):
                also_result = await run_in_tool_gate_pool(
                    gate.on_tool_call,
                    event.title,
                    on_queue_timeout=hook_gate_busy,
                    session_key=session_key,
                    agent=also_agent,
                    app=app,
                    app_run=app_run,
                    served_agent=effective_agent(provider),
                    **hook_gate_kwargs(event),
                    **_waiver_kwargs,
                    classifier_only=policy == ToolApprovalPolicy.READ_ONLY,
                )
            if also_result.action == TOOL_DENY or tool_result.action == TOOL_AUTO_APPROVE:
                tool_result = also_result
        if tool_result.action == TOOL_DENY:
            # A hook deny is either a hard security check or the governance
            # ceiling. Only the former says the attempt itself was the problem,
            # and the distinction rides on the result's own field rather than
            # its reason text.
            _log(
                "denied",
                error=tool_result.reason,
                metadata={
                    "mechanism": (
                        "always_deny_hook" if tool_result.security_deny else "policy_deny"
                    ),
                    **({"rule_id": tool_result.tier} if tool_result.tier else {}),
                },
            )
            reject_kwargs = host_reject_kwargs(event, tool_result.reason, cause=DENY_CAUSE_POLICY)
            await _steer_host_deny(
                provider,
                event,
                tool_result.reason,
                cause=DENY_CAUSE_POLICY,
                reason_sent=bool(reject_kwargs),
            )
            await provider.reject_tool(event.request_id, **reject_kwargs)
            return False
        if tool_result.action == TOOL_AUTO_APPROVE and not _held:
            if policy == ToolApprovalPolicy.READ_ONLY and not tool_result.read_only:
                # READ_ONLY honours the classifier's verdict alone, and the
                # result says which route produced it: ``read_only`` is set only
                # by the read-only classifier, never by a grant (the operator's
                # `auto_approve_tools` globs, the app-own-server rule), which
                # vouches for the caller and says nothing about the call's
                # effect. The gate is asked classifier-only above, so an
                # untagged auto-approve here comes from a gate that does not
                # carry the tag — a double, a tier that omits it — and this
                # surface has no approver to hand it to. Refuse, as policy
                # state: the same call is allowed where a card exists.
                _log("rejected", metadata={"reason": "read_only_policy_unclassified"})
                _why = "this surface is read-only and the call could not be proven read-only"
                reject_kwargs = host_reject_kwargs(event, _why, cause=DENY_CAUSE_SURFACE_POLICY)
                await _steer_host_deny(
                    provider,
                    event,
                    _why,
                    cause=DENY_CAUSE_SURFACE_POLICY,
                    reason_sent=bool(reject_kwargs),
                )
                await provider.reject_tool(event.request_id, **reject_kwargs)
                return False
            # The hook granted this by NAME (its `auto_approve_tools` globs, or
            # the read-only allowlist). Verify it UNCONDITIONALLY: this helper
            # serves unattended callers (cron / autonudge / heartbeat / Meetings
            # transcript turns), some of which pass no approver, and the shell
            # resolves the command's program names again through a PATH that can
            # lead with agent-writable directories. A refusal DOWNGRADES to the
            # caller's normal path — the interactive approver when one is
            # present, else deny-by-default (reject) below — never a
            # silent auto-approve of a shadowed name on an unwatched turn.
            _ng_refusal = await name_grant.refusal_for_event(event)
            if _ng_refusal is None:
                return await _approve(metadata={"reason": "hook_auto_approve"})
            if name_grant.should_log_decline(session_key, _ng_refusal):
                logger.warning(
                    "declining a hook auto-approve: %s; the request falls through "
                    "to this caller's approval path",
                    _ng_refusal.log_text,
                )
            name_grant.log_decline(
                source="",
                session_key=session_key,
                agent=agent,
                event=event,
                refusal=_ng_refusal,
                tier="hook_auto_approve",
                sel_factory=sel,
            )
            # No interactive approver on this caller: the hook grant was the
            # only positive authorization and it was withheld, so fall through
            # to deny-by-default rather than the caller-less auto-approve below.
            if on_tool_approval is None:
                _log("rejected", metadata={"reason": "name_grant_headless_reject"})
                _why = (
                    "the hook's name-based grant was withheld ("
                    f"{_ng_refusal.log_text}) and this surface has no approver"
                )
                reject_kwargs = host_reject_kwargs(event, _why, cause=DENY_CAUSE_SURFACE_POLICY)
                await _steer_host_deny(
                    provider,
                    event,
                    _why,
                    cause=DENY_CAUSE_SURFACE_POLICY,
                    reason_sent=bool(reject_kwargs),
                )
                await provider.reject_tool(event.request_id, **reject_kwargs)
                return False

    if policy == ToolApprovalPolicy.READ_ONLY:
        # Everything the hook gate did not deny (rejected above) or positively
        # classify as read-only (approved above, name-grant verified) lands
        # here: `allow` results, and auto-approves whose name grant was
        # withheld (a grant-shaped auto-approve is refused above, before the
        # name check). Where the interactive Reads mode would fall through to the
        # approval card, this policy refuses — reject is the fallback, and it
        # runs BEFORE the interactive callback so a caller passing one cannot
        # widen the policy.
        _log("rejected", metadata={"reason": "read_only_policy"})
        _why = "this surface is read-only and the call was not classified read-only"
        reject_kwargs = host_reject_kwargs(event, _why, cause=DENY_CAUSE_SURFACE_POLICY)
        await _steer_host_deny(
            provider, event, _why, cause=DENY_CAUSE_SURFACE_POLICY, reason_sent=bool(reject_kwargs)
        )
        await provider.reject_tool(event.request_id, **reject_kwargs)
        return False

    # A git read the gate's read-only tier declined (git reads `.git/config`,
    # whose `core.fsmonitor` / `core.hooksPath` name a program no text
    # classifier sees) falls through to the surface's approver. With no
    # approver on a hook-based surface (an app turn before a gateway registers
    # its prompt), the default below would run it unchecked -- not even the
    # name-grant check the read-only approve ran -- so it is refused instead.
    if policy == ToolApprovalPolicy.HOOK_BASED and hooks and on_tool_approval is None:
        _git_command = name_grant.shell_command_for_event(event)
        # A git command that may write a file through a flag
        # (`git blame --output=F`) is refused here too, not auto-approved.
        if (
            _git_command
            and command_invokes_git(_git_command)
            # Refuses on a read verdict, so it reads the verdict without the
            # Windows arm, which would otherwise let more through here.
            and (
                looks_read_only_off_windows(_git_command)
                or may_write_through_git_flag(_git_command)
            )
        ):
            _log("rejected", metadata={"reason": "git_read_headless_reject"})
            _why = (
                "a git command is never auto-approved as a read (git runs programs "
                "its repository config names) and this surface has no approver"
            )
            reject_kwargs = host_reject_kwargs(event, _why, cause=DENY_CAUSE_SURFACE_POLICY)
            await _steer_host_deny(
                provider,
                event,
                _why,
                cause=DENY_CAUSE_SURFACE_POLICY,
                reason_sent=bool(reject_kwargs),
            )
            await provider.reject_tool(event.request_id, **reject_kwargs)
            return False

    if _held and on_tool_approval is None:
        if _bot_held:
            _log("rejected", metadata={"reason": "bot_limit_held_headless"})
            _why = (
                "this call falls under a Bot limit that could not be applied as written ("
                + "; ".join(_bot_held)
                + "), so a person must approve it, and this surface has no approver"
            )
        else:
            _log("rejected", metadata={"reason": person_ask.headless_reason(_person_held)})
            _why = (
                "; ".join(_person_held)
                + ", so a person must approve it, and this surface has no approver"
            )
        reject_kwargs = host_reject_kwargs(event, _why, cause=DENY_CAUSE_SURFACE_POLICY)
        await _steer_host_deny(
            provider, event, _why, cause=DENY_CAUSE_SURFACE_POLICY, reason_sent=bool(reject_kwargs)
        )
        await provider.reject_tool(event.request_id, **reject_kwargs)
        return False

    # Interactive approval if callback provided
    if on_tool_approval:
        try:
            answer = await _ask_person(
                provider,
                event,
                on_tool_approval,
                _held,
                late if request_is_agents_own(event) else None,
            )
        except ApprovalDeferred:
            _why = WAITING_FOR_APPROVAL
            _log("rejected", error=_why, metadata={"reason": "approval_deferred"})
            reject_kwargs = host_reject_kwargs(event, _why, cause=DENY_CAUSE_APPROVAL_DEFERRED)
            await _steer_host_deny(
                provider,
                event,
                _why,
                cause=DENY_CAUSE_APPROVAL_DEFERRED,
                reason_sent=bool(reject_kwargs),
            )
            await provider.reject_tool(event.request_id, **reject_kwargs)
            return False
        if answer.expired:
            # Nobody answered before the prompt's window closed: the host
            # declined, so the model is told nobody refused it.
            _log("rejected", metadata={"reason": "approval_expired"})
            _why = "the approval prompt went unanswered"
            reject_kwargs = host_reject_kwargs(event, _why, cause=DENY_CAUSE_APPROVAL_TIMEOUT)
            await _steer_host_deny(
                provider,
                event,
                _why,
                cause=DENY_CAUSE_APPROVAL_TIMEOUT,
                reason_sent=bool(reject_kwargs),
            )
            await provider.reject_tool(event.request_id, **reject_kwargs)
            return False

        if answer.by_host:
            # The approver declined for the host: nobody said no.
            _cause = answer.cause or DENY_CAUSE_SURFACE_POLICY
            _log("rejected", metadata={"reason": "host_declined", "cause": _cause})
            _why = answer.why or host_decline_why(_cause)
            reject_kwargs = host_reject_kwargs(event, _why, cause=_cause)
            await _steer_host_deny(
                provider,
                event,
                _why,
                cause=DENY_CAUSE_SURFACE_POLICY if not answer.cause else answer.cause,
                reason_sent=bool(reject_kwargs),
            )
            await provider.reject_tool(event.request_id, **reject_kwargs)
            return False

        if not answer.approved:
            # The person said no: no notice (kiro-cli's wording is the truth
            # here), but the audit still precedes the wire like every other deny.
            _log("rejected", metadata={"reason": "interactive_rejected"})
            await provider.reject_tool(event.request_id)
            return False
        if answer.by_person:
            return await _approve("approved", metadata={"reason": "interactive_approved"})

    # Default: auto-approve
    return await _approve()
