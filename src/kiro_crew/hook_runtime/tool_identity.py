"""What a tool call IS: the gate's typed input (:class:`ToolCall`), the
non-model-authored identity tests (the computer-use observation test among them),
the first-party app and builtin-agent registries' readers and writers, the canonical
MCP reference, the title normalization and the pattern matchers.

Composed onto ``kiro_crew.hooks``; see :mod:`kiro_crew.hook_runtime`.
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from kiro_crew.hooks import (
        _BUILTIN_APP_AGENTS,
        _BUILTIN_APP_MCP_SERVERS,
        _BUILTIN_APP_NAMES,
        _CODE_READ_ONLY_OPERATIONS,
        _FIRST_PARTY_READ_ONLY_MCP_TOOLS,
        _GLOBAL_INLINE_FLAGS_RE,
        _HOST_READ_ONLY_BUILTIN_TOOLS,
        _HOST_SEARCH_BUILTIN_TOOLS,
        _MCP_ARGS_MAX_STRING,
        _TITLE_ONLY_GRANT_NOTED,
        _TITLE_ONLY_GRANT_NOTED_CAP,
        _TITLE_TRUNCATION_MARKER,
        _TOOL_REGEX_CACHE_MAX,
        _TOOL_TITLE_PREFIXES,
        CORE_MCP_SERVER,
        CU_CLASS_OBSERVE,
        CU_MCP_SERVER,
        DEEPSEEK_READ_ONLY_TOOLS,
        KIRO_TOOL_ALIASES,
        TOOL_AUTO_APPROVE,
        SpecDeniedGrant,
        SpecParentLimits,
        ToolHookResult,
        _bounded_pattern_search,
        _every_operation_names_a_path,
        _tool_regex_cache,
        _tool_regex_cache_lock,
        _unevaluated_tool_regexes,
        as_parent_limits,
        as_spec_denied_grant,
        computer_use_action_classes,
        deepseek_policy_alias,
        logger,
        mcp_title_to_ref,
        policy_aliases,
        security,
        sensitive_path_refusal,
        target_paths,
    )


def event_is_spawn_run(event: object) -> bool:
    """True when a permission event is genuinely the ``spawn_run`` MCP tool.

    The ``auto_approve_subagent_spawn`` rung must key on canonical,
    NON-model-authored identity: ``event.title`` is LLM-authored prose (for
    shell tools ``select_tool_title`` even prefers the model's description),
    so ANY event whose title is forged to ``spawn_run`` — a shell command, a
    re-titled ``send_file``, anything — must never satisfy this rung.

    Canonical identity only, deny-by-default: ``event.tool_name`` (from
    ``_meta.kiro``, never model-authored) must be ``spawn_run``, carry the
    ``mcp_identity_trusted`` provenance flag (non-emptiness alone is not
    proof of provenance; a future inline population path must fail closed),
    and be served by the crew's own MCP server (``CORE_MCP_SERVER``), so a
    foreign server or a built-in that merely NAMES a tool ``spawn_run``
    cannot ride the rung.

    The title must ALSO read ``spawn_run``. Not as identity — the title is
    forgeable and never sufficient — but because the channel PreToolUse gate
    (``build_tool_gate``) keys deny rules on the title: a genuine spawn whose
    display title was rephrased must fall to the approval ladder rather than
    let this rung approve past a title-keyed deny that would otherwise have
    fired. This exactly preserves the rung's pre-fix approval surface (title
    ``spawn_run``), minus the forgeries.

    There is deliberately NO title fallback: on a backend that does not emit
    ``_meta.kiro`` (or on the correlated provenance-cache miss) the rung
    simply does not fire and the request falls to the channel's normal
    approval ladder (session trust / YOLO / interactive) — a downgrade,
    never a hard block.
    """
    return (
        (getattr(event, "title", "") or "") == "spawn_run"
        and (getattr(event, "tool_name", "") or "") == "spawn_run"
        and bool(getattr(event, "mcp_identity_trusted", False))
        and (getattr(event, "mcp_server_name", "") or "") == CORE_MCP_SERVER
    )


@dataclass(frozen=True)
class ToolCall:
    """One tool call, as the gate judges it: every fact about the CALL, none about
    the surface that asks.

    ``HookManager.judge`` takes one of these; ``HookManager.on_tool_call`` is the
    keyword form that builds one. Who is asking (``session_key`` / ``agent`` /
    ``app``) and in which mode (``classifier_only``) are the judge's own arguments,
    because they describe the consultation, not the call. Every field but ``title`` defaults to
    the gate's "unknown" value, so a caller that cannot supply a fact loses only
    the tier that reads it, never gains a grant.
    """

    #: The display title / pill label. For shell tools it may be an LLM-authored
    #: ``description`` rather than the literal command (``select_tool_title`` in
    #: ``acp/_dispatch_parts/surfaced_text.py`` prefers ``description`` over ``command``), so it is
    #: UNTRUSTED for security decisions: every deny tier also runs against
    #: ``command`` when one is present, and a match on EITHER denies. A shell
    #: call without a verified MCP identity has its ``auto_approve_tools`` grant
    #: read from ``command``, never the title (``shell_grant_match``).
    title: str
    #: The ACP semantic kind (``read``/``edit``/``fetch``/…), passed through
    #: verbatim from the frame, so an arbitrary agent-influenced string. It lets
    #: the gate enforce the path/host scopes a title cannot carry
    #: (``filesystem.write``, ``network.egress``) and drives the read-only
    #: classifier's allow-list.
    kind: str = ""
    #: The real tool arguments (``path``/``url``/…). The sensitive-path keystone
    #: and the write-protected tier read every path spelling in them, a
    #: search-shaped call's scope reaches the deny tiers only through them
    #: (``_search_deny_target``), and governance derives its argument scopes
    #: (``filesystem.*``, ``network.egress``) from them. ``None`` loses that
    #: argument coverage (the write-protected tier still judges a ``diff_path``).
    raw_params: dict | None = None
    #: The path the call's ``{"type": "diff"}`` content block named
    #: (``event.diff_path``, cached by ``acp._dispatch`` per scoped toolCallId). A
    #: nonempty one is itself write-plane evidence -- the cache is written only
    #: when a tool_call frame declares a file change -- so the write-protected
    #: tier judges any call carrying one (or declaring the ``edit`` kind) by the
    #: UNION of the params' path spellings and this path, and denies an empty
    #: union: a backend may stream params that carry no path key and name the file
    #: only in that block (mirroring ``llm_helpers._edit_target_denial``). Only
    #: ``raw_params=None`` with no ``diff_path`` falls through -- such an edit has
    #: nothing to judge there and keeps the other tiers' coverage.
    diff_path: str = ""
    #: The raw executable command, when the caller recovered one
    #: (``AcpEvent.shell_command``). The ground truth for a shell tool: a caller
    #: that has it MUST pass it, which closes the bypass where a benign title hid
    #: a dangerous command.
    command: str | None = None
    #: The client's own shell classification of the frame. A shell call whose
    #: ``command`` could not be recovered is DENIED rather than judged on its
    #: untrusted title (deny-by-default).
    is_shell: bool = False
    #: ``_meta.kiro.mcpServerName`` (``AcpEvent.mcp_server_name``): NON-model-
    #: authored, set by kiro-cli ONLY for MCP-served calls and empty for shell and
    #: built-in tools. The trusted discriminator "this call was genuinely served by
    #: MCP server X" -- the app-own-server grant keys on THIS, never on the title,
    #: so a forged ``mcp__<app>:srv__x`` title cannot win it. Empty fails closed.
    mcp_server: str = ""
    #: ``_meta.kiro.toolName`` (``AcpEvent.tool_name``). Despite the name it is NOT
    #: MCP-only: kiro-cli sets it for every tool call it serves, built-ins
    #: included. So it is evaluated on the deny and governance planes whenever
    #: present, server or no server, and with ``mcp_server`` the gate composes the
    #: canonical ``mcp__<server>__<tool>`` name and the ``@server/tool`` reference.
    #: Both are ADDED to the title and command checks, never substituted for them:
    #: the identity says WHICH tool runs, the title and command carry the path,
    #: command and content signals it does not. Empty means the tool cannot be
    #: identified, so the own-server grant does not fire.
    mcp_tool: str = ""
    #: ``AcpEvent.mcp_identity_trusted``: the server/tool pair came from the
    #: ``_meta.kiro`` parse this client made of the tool_call frame, not from an
    #: inline payload or a hand-built event. Non-emptiness alone is not
    #: provenance. Gates the identity-keyed operator grant and the host-known
    #: read-only built-in proof.
    identity_trusted: bool = False
    #: ``AcpEvent.mcp_identity_unreadable``: the frame PRESENTED an MCP server or
    #: tool name Crew cannot read (``identity_unreadable_reason`` says which
    #: check), so ``mcp_tool`` is empty because the name could not be retained,
    #: not because there was none. The exact ``@server/tool`` deny it may be
    #: under cannot be checked, so the gate denies the call outright rather than
    #: judging it by title.
    identity_unreadable: bool = False
    #: ``AcpEvent.mcp_identity_unreadable_reason``: the check that set
    #: ``identity_unreadable``, which the gate's deny names.
    identity_unreadable_reason: str = ""
    #: ``AcpEvent.kas_builtin_ids``: the permission event came from a harness in
    #: ``ACP_BACKENDS_PERMISSION_KIND_FROM_TOOL_CALL`` (KAS), whose built-in ids
    #: (``read_file``, ``run_command``) are the ones ``platform.tool_names``
    #: maps to kiro-cli policy names. Only then does the gate read a bare
    #: built-in id under its kiro-cli name (``GateFacts.policy_alias_names``,
    #: the read-only proof): another harness that stamps the same bare id is
    #: judged under that id alone, exactly as on main.
    kas_builtin_ids: bool = False
    #: ``AcpEvent.spec_granted_builtins``: the built-ins the KAS session's own
    #: agent spec grants that its KAS policy keeps at ``ask``, written by the
    #: session handle from the projection it registered. Read by the
    #: ``spec-builtin-grant`` tier only, after every deny tier and governance.
    #: Empty (every other harness, a sub-session, a hand-built call) grants nothing.
    spec_granted_builtins: frozenset[str] = frozenset()
    #: ``AcpEvent.spec_hook_held``: the ``@server/tool`` grants of the KAS session's
    #: own agent a PreToolUse hook kept at ``ask``. Read by the ``batch-guard-grant``
    #: row only, and only when the surface fires those hooks
    #: (``GateFacts.pre_tool_hooks_fire``). Empty grants nothing.
    spec_hook_held: frozenset[str] = frozenset()
    #: ``AcpEvent.spec_granted_commands``: the KAS session's own agent's
    #: ``toolsSettings.shell.allowedCommands`` as Python regexes, written the same
    #: way. Read by the ``spec-builtin-grant`` tier only, against the recovered
    #: ``command``. Empty grants nothing.
    spec_granted_commands: tuple[str, ...] = ()
    #: ``AcpEvent.spec_shell_allowlist``: when the KAS or claude session's own agent sets
    #: ``toolsSettings.shell.denyByDefault``, the only commands its shell may run;
    #: ``None`` otherwise. Read by the ``spec-shell-allowlist`` tier, which REFUSES
    #: a shell call none matches. A restriction, never a grant.
    spec_shell_allowlist: tuple[str, ...] | None = None
    #: ``AcpEvent.spec_write_allowlist``: when the KAS or claude session's own agent sets
    #: ``toolsSettings.fs_write.fallbackAction: "deny"``, the absolute globs its
    #: write tool may touch; ``None`` otherwise. Read by the
    #: ``spec-write-allowlist`` tier, which REFUSES a file write none covers. A
    #: restriction, never a grant.
    spec_write_allowlist: tuple[str, ...] | None = None
    #: ``AcpEvent.spec_write_cwd``: the KAS or claude session's own directory, which the
    #: ``spec-write-allowlist`` tier joins a relative write target to. ``""``
    #: leaves a relative target uncovered.
    spec_write_cwd: str = ""
    #: ``AcpEvent.session_cwd``: the folder the host started or bound the session
    #: in. The read-only tier auto-approves a Windows read of a share at or under it.
    session_cwd: str = ""
    #: ``AcpEvent.scratch_binding``: the ``KIROCREW_SCRATCH`` value the host gave the
    #: session's process, which the self-kill floor writes into a ``$KIROCREW_SCRATCH/...``
    #: read (``security.self_kill_scratch_var``). ``""`` leaves the read refused, as on main.
    scratch_binding: str = ""
    #: ``AcpEvent.spec_denied_grant``: grants that hold only after the
    #: ``spec-denies`` row finds no deny naming the call. ``None`` grants nothing.
    spec_denied_grant: SpecDeniedGrant | None = None
    #: ``AcpEvent.spec_unjudged_denies``: a Bot worker's ``deniedCommands`` entries
    #: neither KAS nor the gate can judge. Read by the ``spec-unjudged-denies`` tier,
    #: which REFUSES a shell call that is not read-only. A restriction, never a grant.
    spec_unjudged_denies: tuple[dict[str, Any] | str, ...] = ()
    #: ``AcpEvent.spec_shell_readonly``: the KAS session's own agent sets
    #: ``autoAllowReadonly: true`` beside ``denyByDefault``, so the
    #: ``spec-shell-allowlist`` tier lets a read-only command past for the
    #: read-only tier to answer. ``False`` lifts nothing.
    spec_shell_readonly: bool = False
    #: ``AcpEvent.spec_granted_paths``: the KAS session's own agent's write
    #: ``allowedPaths`` as absolute globs. Read by the ``spec-builtin-grant`` tier
    #: only, against every target of a file write. Empty grants nothing.
    spec_granted_paths: tuple[str, ...] = ()
    #: ``AcpEvent.spec_granted_read_paths``: the same for the read ``allowedPaths``,
    #: against the target of a file read. Empty grants nothing.
    spec_granted_read_paths: tuple[str, ...] = ()
    #: ``AcpEvent.spec_parent_limits``: for a KAS sub-agent run, one
    #: ``SpecParentLimits`` per agent above it. Read by the ``spec-parent-limits``
    #: row only, which REFUSES what any of them refuses. Empty refuses nothing.
    spec_parent_limits: tuple[SpecParentLimits, ...] = ()
    #: ``AcpEvent.harness_builtin_tool``: the kiro-cli read built-in a claude call
    #: is for, from the name claude-agent-acp stamped on the tool_call frame. A
    #: deny target, so a rule on ``web_fetch`` binds claude's WebFetch, and the
    #: claude half of the read-only built-in proof. Never a grant.
    harness_builtin_tool: str = ""
    #: The URL of a proven web fetch (:func:`proven_fetch_url`), which the path rule
    #: does not resolve. Empty for every other call.
    fetch_url: str = ""
    #: ``AcpEvent.deepseek_tool_name``: the DeepSeek Harness tool a call is for, as
    #: its tool_call frame stated it. Read by the gate on a ``classifier_only``
    #: (READ_ONLY) turn only: a deny target and a governance identity under both
    #: its own name and its kiro-cli policy name, and the deepseek half of the
    #: read-only built-in proof.
    deepseek_tool_name: str = ""
    #: The ``mcp__<server>__<tool>`` name the harness's own ``tool_call`` frame
    #: stated for the call (:func:`stated_mcp_name`). claude-agent-acp sends no
    #: ``_meta.kiro`` and titles an MCP call ``<server>: <tool>``, so this is the
    #: only place such a call keeps the name a deny rule is written in. A deny
    #: target, and the ``mcp-auto-deny`` tier's reading of a call with no server.
    #: Never a grant: which ``__`` ends the server is a guess.
    stated_mcp_name: str = ""
    #: Whether the name the harness's own ``tool_call`` frame stated
    #: (``AcpEvent.harness_tool_id``) is one of claude's file-write built-ins
    #: (:func:`kiro_crew.agent_sdk.is_claude_file_write`). claude-agent-acp states
    #: ``NotebookEdit`` as kind ``other`` with no diff block, so only this name puts
    #: it before the ``spec-write-allowlist`` row. Read by that row alone; never a grant.
    stated_file_write: bool = False
    #: ``AcpEvent.stated_commands``: the command that only a codex approval request states,
    #: for a call titled "Read file 'a'", as script and as line. More texts for the shell rules, the deny rules
    #: and governance's ``commands`` scope (:attr:`GateFacts.raw_shell_commands`). Never a grant.
    stated_commands: tuple[str, ...] = ()
    #: The ``spawn_run`` target the governance spawn policy judges.
    spawn_target: str = ""
    #: The engine or adapter named the call its backend's own sub-agent tool
    #: (:func:`names_subagent_tool`), so the spawn policy judges it with or without
    #: a target. Never a grant.
    subagent_tool: bool = False
    #: The agent that ACTUALLY ran (``read_effective_agent``), never the slot's
    #: alias: the app-own-server grant recovers a builtin app's identity from it
    #: for a slot that carries none. Not on the event, so ``from_event`` leaves it
    #: empty unless the site overrides it; empty yields no identity (fail-closed).
    resolved_agent: str = ""
    #: The agent the session was started with (``wrapper_chain.effective_agent``,
    #: the reading behind ``resolved_agent``), for a surface that stamps no
    #: ``resolved_agent``. A subagent and a task step stamp the one the session's own
    #: switch moved it to; else a subagent stamps the agent its run names, since its
    #: shared runtime's ``_agent`` is the parent's. Read only to check a standing
    #: grant's launch binding (``tool_grant_launch_audit``), so it lends no app
    #: identity. Not on the event; empty leaves the binding unchecked.
    served_agent: str = ""
    #: ``(app, agent)`` of an unattended run that has no slot: the app the gateway
    #: stamped on the run (a cron job's ``created_by``) and the agent that actually
    #: ran it. Read by the ``app-own-tools`` grant alone, and only when the surface
    #: names no app. Not on the event; empty yields no grant (fail-closed).
    app_run: tuple[str, str] = ("", "")

    @classmethod
    def from_event(cls, event: object, **overrides: Any) -> "ToolCall":
        """The call a permission event describes, read duck-typed.

        One extraction for every permission-path dispatcher, so an
        enforcement-relevant event field is threaded ONCE: a site that hand-copies
        the fields it happens to know about drops the ones it does not, and the
        drop is SILENT -- the gate never sees that signal on that surface.

        Each field reads ``getattr`` with the gate's own default, exactly as the
        channel dispatchers did: an ``AcpEvent`` yields its fields verbatim, a
        provider event or test double missing one yields the default, and a
        ``None`` in a string/bool slot is normalised to that default. ``command``
        is ``AcpEvent.shell_command`` (None for a non-shell tool or an
        unrecoverable command); ``mcp_tool`` is the event's ``tool_name`` (the
        ``_meta.kiro`` identity, not the model-authored ``title``).

        ``overrides`` replace a field by name (a surface passes the
        ``resolved_agent`` the event does not carry). A name that is not a field is
        a ``TypeError`` at the site, never a silently ignored keyword.
        """
        from kiro_crew.agent_sdk import is_claude_file_write
        from kiro_crew.agent_sdk.kas_tool_view import worker_deny_records

        unknown = set(overrides) - set(cls.__dataclass_fields__)
        if unknown:
            raise TypeError(
                "ToolCall.from_event: override of a field it does not have: "
                + ", ".join(sorted(unknown))
            )
        values: dict[str, Any] = {
            "title": getattr(event, "title", "") or "",
            "kind": getattr(event, "tool_kind", "") or "",
            "raw_params": getattr(event, "raw_tool_params", None),
            "diff_path": getattr(event, "diff_path", "") or "",
            "command": getattr(event, "shell_command", None),
            "is_shell": bool(getattr(event, "is_shell", False)),
            "mcp_server": getattr(event, "mcp_server_name", "") or "",
            "mcp_tool": getattr(event, "tool_name", "") or "",
            "identity_trusted": bool(getattr(event, "mcp_identity_trusted", False)),
            "identity_unreadable": bool(getattr(event, "mcp_identity_unreadable", False)),
            "identity_unreadable_reason": _plain_str(
                getattr(event, "mcp_identity_unreadable_reason", "")
            ),
            "kas_builtin_ids": bool(getattr(event, "kas_builtin_ids", False)),
            "spec_granted_builtins": _granted_names(getattr(event, "spec_granted_builtins", None)),
            "spec_hook_held": _granted_names(getattr(event, "spec_hook_held", None)),
            "spec_granted_commands": _granted_patterns(
                getattr(event, "spec_granted_commands", None)
            ),
            "spec_shell_allowlist": _allowlist_patterns(
                getattr(event, "spec_shell_allowlist", None)
            ),
            "spec_write_allowlist": _allowlist_patterns(
                getattr(event, "spec_write_allowlist", None)
            ),
            "spec_write_cwd": _plain_str(getattr(event, "spec_write_cwd", "")),
            "session_cwd": _plain_str(getattr(event, "session_cwd", "")),
            "scratch_binding": _plain_str(getattr(event, "scratch_binding", "")),
            "spec_denied_grant": as_spec_denied_grant(getattr(event, "spec_denied_grant", None)),
            "spec_unjudged_denies": worker_deny_records(getattr(event, "spec_unjudged_denies", ())),
            "spec_shell_readonly": getattr(event, "spec_shell_readonly", False) is True,
            "spec_granted_paths": _granted_patterns(getattr(event, "spec_granted_paths", None)),
            "spec_granted_read_paths": _granted_patterns(
                getattr(event, "spec_granted_read_paths", None)
            ),
            "spec_parent_limits": as_parent_limits(getattr(event, "spec_parent_limits", ())),
            "harness_builtin_tool": getattr(event, "harness_builtin_tool", "") or "",
            "fetch_url": proven_fetch_url(event),
            "deepseek_tool_name": getattr(event, "deepseek_tool_name", "") or "",
            "stated_mcp_name": stated_mcp_name(event),
            "stated_file_write": is_claude_file_write(
                _plain_str(getattr(event, "harness_tool_id", ""))
            ),
            "stated_commands": _granted_patterns(getattr(event, "stated_commands", ())),
            "spawn_target": getattr(event, "spawn_target", "") or "",
            "subagent_tool": names_subagent_tool(event),
        }
        values.update(overrides)
        return cls(**values)

    def kwargs(self) -> dict[str, Any]:
        """The event-derived keywords of ``HookManager.on_tool_call`` for this call.

        ``title``, ``resolved_agent``, ``served_agent`` and ``app_run`` are left
        out: a site passes the title positionally and the others beside the surface
        keywords, so a splat of this dict can never collide with any of them.
        """
        return {
            "tool_kind": self.kind,
            "raw_params": self.raw_params,
            "diff_path": self.diff_path,
            "command": self.command,
            "is_shell": self.is_shell,
            "mcp_server_name": self.mcp_server,
            "mcp_tool_name": self.mcp_tool,
            "mcp_identity_trusted": self.identity_trusted,
            "mcp_identity_unreadable": self.identity_unreadable,
            "mcp_identity_unreadable_reason": self.identity_unreadable_reason,
            "kas_builtin_ids": self.kas_builtin_ids,
            "spec_granted_builtins": self.spec_granted_builtins,
            "spec_hook_held": self.spec_hook_held,
            "spec_granted_commands": self.spec_granted_commands,
            "spec_shell_allowlist": self.spec_shell_allowlist,
            "spec_write_allowlist": self.spec_write_allowlist,
            "spec_write_cwd": self.spec_write_cwd,
            "session_cwd": self.session_cwd,
            "scratch_binding": self.scratch_binding,
            "spec_denied_grant": self.spec_denied_grant,
            "spec_unjudged_denies": self.spec_unjudged_denies,
            "spec_shell_readonly": self.spec_shell_readonly,
            "spec_granted_paths": self.spec_granted_paths,
            "spec_granted_read_paths": self.spec_granted_read_paths,
            "spec_parent_limits": self.spec_parent_limits,
            "harness_builtin_tool": self.harness_builtin_tool,
            "fetch_url": self.fetch_url,
            "deepseek_tool_name": self.deepseek_tool_name,
            "stated_mcp_name": self.stated_mcp_name,
            "stated_file_write": self.stated_file_write,
            "stated_commands": self.stated_commands,
            "spawn_target": self.spawn_target,
            "subagent_tool": self.subagent_tool,
        }

    def names_fetch_url(self, text: str) -> bool:
        """*text* is this call's proven fetch URL (:attr:`fetch_url`) or ``Fetch <url>``."""
        return is_fetch_url_text(text, self.fetch_url)


def _granted_names(value: object) -> frozenset[str]:
    """``AcpEvent.spec_granted_builtins`` as the frozenset the gate reads.

    A test double or provider event without the field, or with anything that is
    not a set of strings, yields the empty set: no grant.
    """
    if not isinstance(value, (set, frozenset, tuple, list)):
        return frozenset()
    return frozenset(n for n in value if isinstance(n, str) and n)


def _granted_patterns(value: object) -> tuple[str, ...]:
    """``AcpEvent.spec_granted_commands`` as the tuple the gate reads, read like
    :func:`_granted_names`: anything that is not a sequence of strings grants nothing."""
    if not isinstance(value, (tuple, list)):
        return ()
    return tuple(p for p in value if isinstance(p, str) and p)


def _plain_str(value: object) -> str:
    """*value* when it is a string, else ``""``."""
    return value if isinstance(value, str) else ""


def _allowlist_patterns(value: object) -> tuple[str, ...] | None:
    """``AcpEvent.spec_shell_allowlist`` (or ``spec_write_allowlist``) as the gate
    reads it.

    ``None`` (no restriction) only when the event carries ``None`` or no such
    field. Any other value that is not a sequence of strings reads as ``()``, which
    allows no command or path: a malformed restriction never lifts itself.
    """
    if value is None:
        return None
    if not isinstance(value, (tuple, list)):
        return ()
    return tuple(p for p in value if isinstance(p, str) and p)


def raw_shell_commands(call: Any) -> list[str]:
    """*call*'s own ``command``/``cmd`` argument when no shell command was recovered.

    The source ``GateFacts.raw_shell_commands`` judges, shared with soft confirm
    (``security.soft_confirm.event_command``) so the two readings cannot drift.
    Empty for a call that names its MCP server.
    """
    raw_params = call.raw_params
    commands: list[str] = []
    if not call.command and not call.mcp_server and isinstance(raw_params, dict):
        for key in ("command", "cmd"):
            raw_command = raw_params.get(key)
            if isinstance(raw_command, str) and raw_command and raw_command not in commands:
                commands.append(raw_command)
    return commands


def judged_shell_commands(call: Any) -> list[str]:
    """:func:`raw_shell_commands`, and the command that only codex's approval request states
    (:attr:`ToolCall.stated_commands`). For the checks that can only refuse."""
    return [*raw_shell_commands(call), *call.stated_commands]


def governed_command(
    call: Any, identity: tuple[str, ...]
) -> tuple[tuple[str, ...], str, tuple[str, ...]]:
    """*identity*, the shell command that governance judges the call on, and the names only
    an explicit deny reads (``gate_decision``'s ``deny_aliases``).

    A script that only codex's approval request states is one more name of the call, asked
    in the same decision and under ``commands`` alone, so it can only refuse. Quotes round it
    are only how codex sends it, so a list that allows the script need not list them too. A
    program that runs the script is one more command, at a path the agent chose, so it is
    asked in full as well. A call with a command of its own is judged on that one,
    and the script may only deny."""
    own = call.command if call.is_shell and call.command else ""
    names = tuple(f"Running: {each}" for each in call.stated_commands)
    if own or not names:
        return identity, own, names
    import shlex

    script, *line = call.stated_commands
    if line and shlex.split(line[0]) == [script]:
        return (*identity, names[0]), script, names[1:]
    return (*identity, *names), script, ()


def hook_gate_kwargs(event: object, **overrides: Any) -> dict[str, Any]:
    """The event-derived keyword arguments for ``HookManager.on_tool_call``.

    ``ToolCall.from_event(event).kwargs()``, for the dispatchers that consult the
    gate in its keyword form
    (``...hooks.on_tool_call(event.title, session_key=..., **hook_gate_kwargs(event))``).
    The extraction itself is :meth:`ToolCall.from_event`, so a field is threaded
    once for both forms. ``test_hooks.py`` pins this output against ``ToolCall``'s
    fields and the gate's keyword signature (a new gate input must be extracted
    here), and scans the package so no site hand-copies a field.

    ``overrides`` let a surface with a genuinely different event shape replace an
    extracted value by its gate keyword (the Auto-Improvement app's runner recovers the
    command provider-agnostically and falls back from ``tool_kind`` to
    ``tool_purpose``). An override key the helper does not emit is refused: a
    misspelt override would otherwise add a stray kwarg the gate rejects -- or
    worse, one a future gate accepts with a meaning the site never intended -- so
    the failure is loud and at the site. The structural test pins which sites
    override which keys, so a new override is a reviewed change, never drift.
    """
    kwargs = ToolCall.from_event(event).kwargs()
    unknown = set(overrides) - set(kwargs)
    if unknown:
        raise TypeError(
            "hook_gate_kwargs: override of a key it does not extract: " + ", ".join(sorted(unknown))
        )
    kwargs.update(overrides)
    return kwargs


def _host_builtin_alias(mcp_tool_name: str, mcp_server_name: str) -> str:
    """The spec spelling of a host built-in kiro-cli stamped under a short name.

    ``read`` -> ``fs_read``, ``write`` -> ``fs_write``, ``shell`` -> ``execute_bash``
    (:data:`kiro_crew.platform.tool_names.KIRO_TOOL_ALIASES`); ``""`` for any
    other stamp. The deny rules, governance and the read-only proof all resolve a
    stamp through this one call, so a rule written in the spec spelling reaches
    the call the proof would judge. Built-ins only: kiro-cli stamps
    ``mcpServerName`` on every MCP-served call, and a server's own tool called
    ``read`` is not the host's file reader.
    """
    if mcp_server_name:
        return ""
    return KIRO_TOOL_ALIASES.get(mcp_tool_name, "")


def _is_host_read_only_builtin(
    mcp_tool_name: str,
    mcp_server_name: str,
    *,
    mcp_identity_trusted: bool,
    kas_builtin_ids: bool = False,
) -> bool:
    """True when the host-trusted identity names a known read-only BUILT-IN.

    Three facts must hold, and the first is a POSITIVE provenance signal rather
    than an absence:

    * ``mcp_identity_trusted`` — the identity pair was populated from a
      provenance-verified source (``AcpEvent.mcp_identity_trusted``: the
      ``_meta.kiro`` parse this client made of the tool_call frame, carried to
      the permission event through the origin-scoped caches). A pair that
      arrived any other way — an inline payload, an event a caller built by
      hand, a cache miss — says nothing about WHO named the tool, so a
      ``fs_read`` there is prose, not identity. This is the same flag
      ``event_is_spawn_run`` demands before it trusts a tool identity.
    * ``mcp_tool_name`` non-empty — ``_meta.kiro.toolName``, which kiro-cli
      sets for built-ins too. Empty (a backend that omits ``_meta.kiro``, an
      uncached permission event) identifies nothing and matches nothing.
    * ``mcp_server_name`` empty — kiro-cli stamps ``mcpServerName`` on every
      MCP-served call, so an MCP server exposing a tool that happens to be
      called ``fs_read`` carries a server name and fails closed here. Only a
      built-in has no server behind it.

    What this cannot see: a backend that stamps ``toolName`` but never
    ``mcpServerName`` for MCP-served calls. The provenance flag proves the pair
    came from the frame this client parsed, not that the backend honoured the
    stamping contract; that contract belongs to kiro-cli
    (``kiro_tool_identity_meta`` in the engine) and is the one every
    ``mcp_server_name`` consumer in ``kiro_crew.hooks`` already rests on.

    The stamped name is resolved through :func:`_host_builtin_alias` first:
    kiro-cli stamps its file-read built-in ``read`` where the allowlist carries
    ``fs_read``, and without the step a ``READ_ONLY`` surface refuses every file
    read. The allowlist decides what the step may prove: ``write`` and ``shell``
    resolve to names it does not hold and stay unproven.
    """
    if not mcp_identity_trusted:
        return False
    if mcp_server_name or not mcp_tool_name:
        return False
    name = _host_builtin_alias(mcp_tool_name, mcp_server_name) or mcp_tool_name
    if name in _HOST_READ_ONLY_BUILTIN_TOOLS:
        return True
    # A KAS built-in arrives under its own id (``read_file``, ``grep_search``;
    # ``platform.tool_names``), and this allowlist is spelled in kiro-cli's.
    # Read the id under its kiro-cli policy name, the same fold the deny tier
    # applies -- but only for a name the table knows to be the SAME work: the
    # aliases are the read/search family of a kiro-cli read tool, so a KAS
    # ``read_file`` is proven read-only exactly where ``fs_read`` is, and a
    # write alias (``str_replace`` -> ``fs_write``) resolves to a name this
    # allowlist does not carry. Without this a ``--approval reads`` gateway
    # prompted for every KAS read it would have auto-approved on kiro-cli.
    # Only on the KAS harness (``kas_builtin_ids``): the table speaks about KAS's
    # ids, and another harness stamping a bare ``read_file`` is not proven by it.
    if not kas_builtin_ids:
        return False
    return any(alias in _HOST_READ_ONLY_BUILTIN_TOOLS for alias in policy_aliases(mcp_tool_name))


def _is_host_search_builtin_call(
    mcp_tool_name: str,
    mcp_server_name: str,
    raw_params: object,
    *,
    mcp_identity_trusted: bool,
) -> bool:
    """True when a kiro-cli file-search call is proven to only read the files it names.

    The interactive read-only tier's proof for the calls its kind allow-list cannot
    take: kiro-cli stamps ``kind="search"`` on ``grep`` / ``glob`` and
    ``kind="read"`` on every ``code`` call, a rewrite included, so neither kind says
    what runs. What does is the identity kiro-cli stamped and the call's own
    arguments, which are what the tool executes:

    * the identity is host-trusted and names a built-in, by the same rule as
      :func:`_is_host_read_only_builtin` (``mcp_identity_trusted``, no server);
    * the tool is ``grep`` or ``glob`` (:data:`_HOST_SEARCH_BUILTIN_TOOLS`), or
      ``code`` with an ``operation`` in :data:`_CODE_READ_ONLY_OPERATIONS`;
    * every path argument is anchored (:func:`_search_root_anchored`: absolute,
      ``~`` allowed, no ``$VAR`` that expands, a drive on Windows) and there is at
      least one.
      kiro-cli resolves a relative path, or none, against the session's folder,
      while the sensitive-path keystone resolves it against the gateway's own, so
      a ``../`` spelling of a guarded file could pass the keystone. kiro-cli asks
      only for a search outside the session's folder, which names a path anyway;
    * no path argument CONTAINS a sensitive location
      (``security.path_contains_sensitive``). The keystone refuses a root that is
      itself sensitive, but a search walks everything below its root, hidden
      folders included (captured live, 2.35.1), so ``grep`` over the home folder
      reads ``~/.ssh`` while its root names no credential. A check that stalls
      counts as containing one;
    * a ``glob`` pattern neither starts a new root nor climbs out of the one named
      (absolute, ``~`` or a ``..`` segment), since kiro-cli joins it onto the root.

    A call that fails any of these is not refused here; it reaches the prompt it
    reached before.
    """
    if not mcp_identity_trusted or mcp_server_name or not isinstance(raw_params, Mapping):
        return False
    if mcp_tool_name == "code":
        if raw_params.get("operation") not in _CODE_READ_ONLY_OPERATIONS:
            return False
    elif mcp_tool_name not in _HOST_SEARCH_BUILTIN_TOOLS:
        return False
    if mcp_tool_name == "glob":
        pattern = raw_params.get("pattern")
        if not isinstance(pattern, str) or _glob_pattern_leaves_root(pattern):
            return False
    return _builtin_paths_proven(raw_params)


def _is_host_file_read_builtin_call(
    mcp_tool_name: str,
    mcp_server_name: str,
    raw_params: object,
    *,
    mcp_identity_trusted: bool,
) -> bool:
    """True when a kiro-cli file read is proven to only read the files it names.

    The interactive read-only tier's proof for kiro-cli's file reader: its
    permission request carries no ``kind`` (only the tool_call frame states
    ``read``), so the kind allow-list never sees the call, and its ``Reading …``
    title is no form the title fallback takes. All of this must hold:

    * the identity is host-trusted and names a built-in, by the same rule as
      :func:`_is_host_read_only_builtin` (``mcp_identity_trusted``, no server);
    * the tool is the FILE reader, ``read`` or ``fs_read`` after
      :func:`_host_builtin_alias`. ``web_fetch`` and ``web_search`` are host
      read-only built-ins too, but they reach the network, so they get no proof
      here, as :data:`_HOST_SEARCH_BUILTIN_TOOLS` keeps them out of the search one;
    * every operation names its target under a key the argument scan reads and
      none is an Image read (``governance._every_operation_names_a_path``): an
      Image read's ``image_paths`` is not scanned, so its target would be unproven;
    * the path checks of :func:`_is_host_search_builtin_call`
      (:func:`_builtin_paths_proven`). A Directory read lists the tree below its
      path, so a path that contains a sensitive location keeps the prompt.

    A call that fails any of these is not refused here; it reaches the prompt it
    reached before.
    """
    if not mcp_identity_trusted or mcp_server_name or not isinstance(raw_params, Mapping):
        return False
    if (_host_builtin_alias(mcp_tool_name, mcp_server_name) or mcp_tool_name) != "fs_read":
        return False
    return _every_operation_names_a_path(raw_params) and _builtin_paths_proven(raw_params)


def _builtin_paths_proven(
    raw_params: Mapping, base_dir: str = "", *, default: bool = False
) -> bool:
    """Whether a host file built-in's paths name what it reads for the gate as well.

    At least one path argument, the scan not truncated, and every path anchored
    (:func:`_search_root_anchored`) with no sensitive location below it
    (``security.path_contains_sensitive``, which counts a stall as one).

    With an absolute *base_dir*, the session's folder the harness resolves a relative
    path against, a relative path is judged joined to it, and with *default* a call that
    names no path is judged at it, as a search with no root walks that folder.
    """
    paths = target_paths(raw_params)
    if paths.truncated:
        return False
    base = base_dir if os.path.isabs(base_dir) else ""

    def joined(path: str) -> str:
        expanded = os.path.expanduser(path)
        if not base or os.path.expandvars(path) != path:
            return path
        if os.path.isabs(expanded):
            return _on_session_drive(path, base) or path  # ``\\x`` is on the session's drive
        return os.path.join(base, expanded)  # not normpath'd: a link before ``..`` is resolved

    roots = [joined(path) for path in paths] or ([base] if default and base else [])
    if not paths and roots and sensitive_path_refusal(base) is not None:
        return False  # the session folder no argument names is inside a protected one
    return bool(roots) and all(
        _search_root_anchored(root) and not security.path_contains_sensitive(root) for root in roots
    )


def read_only_builtin_paths_proven(call: ToolCall) -> bool:
    """Whether a read built-in on a READ_ONLY turn reads only what the gate judged.

    The ``classifier_only`` row approves a host, claude or DeepSeek read built-in with no
    approver behind it, so a file built-in's arguments must pass
    :func:`_builtin_paths_proven` there, joined to the session's folder: a search or a
    directory read walks below its root, so ``grep`` at ``~`` reads ``~/.ssh`` while its
    root names no credential. A search that names no root is judged at the session's
    folder; a file read must name every target under a scanned key (no Image read). A glob
    pattern may not climb with ``..``, and one that starts its own root (absolute or ``~``)
    is judged at its literal prefix too. ``web_fetch`` and ``web_search`` name no file.
    """
    names = {
        call.mcp_tool,
        _host_builtin_alias(call.mcp_tool, call.mcp_server),
        call.harness_builtin_tool,
        deepseek_policy_alias(call.deepseek_tool_name),
    }
    if call.kas_builtin_ids:
        names.update(policy_aliases(call.mcp_tool))
    if not names & (_HOST_SEARCH_BUILTIN_TOOLS | {"fs_read"}):
        return True
    params = call.raw_params
    if not isinstance(params, Mapping):
        return False
    if "fs_read" in names and not _every_operation_names_a_path(params):
        return False
    pattern = params.get("pattern") if "glob" in names else None
    if pattern is not None:
        if not isinstance(pattern, str) or ".." in re.split(r"[\\/]", pattern):
            return False
        if _glob_pattern_leaves_root(pattern):
            prefix = re.split(r"[*?[{]", pattern, maxsplit=1)[0]
            root = prefix if prefix == pattern else os.path.dirname(prefix)
            root = _on_session_drive(root, call.session_cwd) or root
            if not _builtin_paths_proven({"path": root}):
                return False
            if engine_path_refusal(root, call.session_cwd) is not None:
                return False  # a root inside a protected folder contains none
    # An event with no session folder stamped is judged in the gateway's own folder, the
    # frame the keystone always used for it.
    base = call.session_cwd if os.path.isabs(call.session_cwd) else os.getcwd()
    return _builtin_paths_proven(params, base, default="fs_read" not in names)


def engine_path_refusal(path: str, session_cwd: str) -> str | None:
    """The sensitive-path keystone for a path a harness opens in its OWN process.

    A harness resolves a relative path against the session's folder
    (``ToolCall.session_cwd``), not the gateway's, so the keystone judges it joined
    there, and as the gateway reads it too, so no spelling refused before passes now.
    A spelling that names the opening process (:func:`_names_opening_process`) is
    refused as written: the gateway would resolve it against itself.
    """
    base = session_cwd if os.path.isabs(session_cwd) else ""
    refusal = opening_process_refusal(path, base)
    if refusal is not None:
        return refusal
    refusal = sensitive_path_refusal(path, base) if base else None
    if refusal is None and (not base or not os.path.isabs(os.path.expanduser(path))):
        refusal = sensitive_path_refusal(path)
    on_drive = _on_session_drive(path, base) if refusal is None else ""
    if on_drive:
        refusal = sensitive_path_refusal(on_drive)
    return refusal


def _on_session_drive(path: str, base: str, pathmod: Any = os.path) -> str:
    """*path* on *base*'s drive when Windows reads it there, else ``""``.

    ``\\x`` (rooted, no drive) names a folder on each process's current drive: the
    harness's is the session's, the gateway's may be another, and ``isabs`` reads it
    as absolute, so it is not joined to the session folder. ``pathmod`` is
    ``os.path``; a test passes ``ntpath`` to read a path the Windows way on any host.
    """
    if pathmod.__name__ != "ntpath" or not base:
        return ""
    drive = pathmod.splitdrive(base)[0]
    expanded = pathmod.expanduser(path)
    if not drive or pathmod.splitdrive(expanded)[0] or expanded[:1] not in ("\\", "/"):
        return ""
    return drive + expanded


def opening_process_refusal(path: str, base_dir: str = "") -> str | None:
    """:func:`_names_opening_process` as reason-or-``None``; a resolver stall gets the
    unverifiable wording, never a match's, so a retry is told to wait, not re-spell;
    running out of ``..`` resolutions gets the same prefix, telling it to re-spell."""
    try:
        named = _names_opening_process(path, base_dir)
    except security.PathResolutionStalled:
        return (
            f"{security.UNVERIFIABLE_PATH_PREFIX} (a folder before a '..' could not be "
            f"resolved in time), so it is refused fail-closed. This is NOT a match. Retry "
            f"the same call after a short wait; do not re-spell it. Path: {path!r}"
        )
    except _TooManyClimbs:
        return (
            f"{security.UNVERIFIABLE_PATH_PREFIX} (more than eight '..' steps "
            f"to resolve in a path with a 'proc' or 'dev' folder), so it is refused "
            f"fail-closed. This is NOT a match. Spell the path with fewer '..' steps, "
            f"or as an absolute path. Path: {path!r}"
        )
    return f"Blocked: access to sensitive path: {path}" if named else None


class _TooManyClimbs(Exception):
    """The walk in :func:`_names_opening_process` ran out of ``..`` resolutions."""


def _names_opening_process(path: str, base_dir: str = "") -> bool:
    """Whether *path* names whichever process opens it, on a POSIX gateway.

    ``/proc/self``, ``/proc/thread-self``, a ``/proc/<pid>`` folder, ``/dev/fd`` and
    ``/dev/std{in,out,err}``. The gateway resolves ``/proc/self/cwd`` to its own folder
    while a harness opening the same string reads its session's folder, so
    ``/proc/self/cwd/../.aws/credentials`` passed the keystone and read the credential.
    ``/proc/<pid>`` is included because a sandboxed harness can run in its own pid
    namespace.

    The path, after ``$VAR`` and ``~`` expansion and joining a relative path to
    *base_dir*, is walked one component at a time as the kernel walks it: the folder
    before each ``..`` is resolved first (the keystone's bounded resolver; a stall
    raises), so a link such as ``/var/run`` -> ``/run`` steps out where the kernel
    does. The walk refuses on reaching one of the names above, or a ``/proc`` or
    ``/dev`` entry that is a link into ``self`` (``/proc/net``). A path with no
    ``proc`` or ``dev`` component is not walked; past eight resolved ``..`` steps the
    walk raises ``_TooManyClimbs``, which :func:`opening_process_refusal` refuses with
    the unverifiable wording. Components are kept as a list, so a step costs nothing
    and only a ``..`` (at most eight) builds the folder's full spelling.
    shortcut: a symlink elsewhere whose target is such a spelling is still resolved in
    the gateway; refuse on the resolved forms too if a file tool can be pointed at one.
    """
    if os.name == "nt":
        return False
    expanded = os.path.expanduser(os.path.expandvars(path))
    if base_dir and not os.path.isabs(expanded):
        expanded = os.path.join(base_dir, expanded)
    if not os.path.isabs(expanded):
        return False
    parts = re.split(r"/+", expanded)
    if "proc" not in parts and "dev" not in parts:
        return False  # no component can reach either pseudo filesystem
    process = {"proc": r"self|thread-self|\d+", "dev": r"fd|stdin|stdout|stderr"}
    budget = 8  # the keystone resolver's own per-path budget
    stack: list[str] = []
    for part in parts:
        if part in ("", "."):
            continue
        if part == "..":
            if stack:
                budget -= 1
                if budget < 0:
                    raise _TooManyClimbs
                folder = _resolved_folder(os.path.join("/", *stack))
                stack = [c for c in re.split(r"/+", os.path.dirname(folder)) if c]
            continue
        stack.append(part)
        if len(stack) == 2 and stack[0] in process:
            if re.fullmatch(process[stack[0]], part):
                return True
            if _links_into_self(os.path.join("/", stack[0], part)):
                return True
    return False


def _resolved_folder(folder: str) -> str:
    """*folder* with every link resolved, by the keystone's bounded resolver.

    A stall raises (``security.PathResolutionStalled``). With no answer the lexical
    spelling stands, as the keystone's own lexical fallback does."""
    forms = [f for f in security._resolved_forms_bounded(folder) if os.path.isabs(f)]
    real = [f for f in forms if f != folder]
    return os.path.normpath((real or forms or [folder])[0])


def _links_into_self(entry: str) -> bool:
    """Whether the ``/proc`` or ``/dev`` entry *entry* is a link into the opener's own
    process folder (``/proc/net`` -> ``self/net``). Pseudo filesystems: no stall."""
    try:
        target = os.readlink(entry)
    except OSError:
        return False
    joined = os.path.normpath(os.path.join(os.path.dirname(entry), target))
    return bool(re.match(r"/proc/(?:self|thread-self|\d+)(?:/|$)", joined))


def _search_root_anchored(path: str, pathmod: Any = os.path) -> bool:
    """Whether a search root names one folder for kiro-cli and for the gate alike.

    Absolute after ``~``. A ``$VAR`` that expands is refused: the sensitive-path
    matcher expands variables and would judge a folder other than the literal one
    the tool walks. On Windows the root must carry a drive, since ``\\x`` is
    relative to each process's current drive. ``pathmod`` is ``os.path``; a test
    passes ``ntpath`` to read a path the Windows way on any host.
    """
    if pathmod.expandvars(path) != path:
        return False
    expanded = pathmod.expanduser(path)
    if not pathmod.isabs(expanded):
        return False
    return pathmod.__name__ != "ntpath" or bool(pathmod.splitdrive(expanded)[0])


def _glob_pattern_leaves_root(pattern: str, pathmod: Any = os.path) -> bool:
    """Whether a glob pattern names a root of its own or climbs out of the one given.

    ``pathmod`` is ``os.path``; a test passes ``ntpath`` to read a pattern the
    Windows way on any host. On Windows a leading separator, a drive prefix
    (``C:``, ``C:\\``) or a UNC root starts a new root even when ``ntpath.isabs``
    returns false for one separator (Python 3.13+).
    """
    if pattern.startswith("~") or pathmod.isabs(pattern):
        return True
    if pathmod.__name__ == "ntpath":
        if pattern[:1] in ("/", "\\") or pathmod.splitdrive(pattern)[0]:
            return True
    # Both separators: kiro-cli on Windows reads either one.
    return ".." in re.split(r"[\\/]", pattern)


def _is_first_party_read_only_mcp_tool(
    mcp_tool_name: str, mcp_server_name: str, *, mcp_identity_trusted: bool
) -> bool:
    """True when the host-trusted identity names one of Kiro Crew's OWN read-only MCP tools.

    The MCP counterpart of :func:`_is_host_read_only_builtin`, with the same
    positive provenance rule and the opposite server rule:

    * ``mcp_identity_trusted`` -- the pair came from the ``_meta.kiro`` parse this
      client made of the tool_call frame, never from an inline payload, a title or
      a hand-built event. On a harness that stamps no identity the flag is False
      and nothing is proven.
    * ``mcp_server_name`` AND ``mcp_tool_name`` non-empty -- a trusted cache hit
      on two empty strings is a built-in, not an MCP call, and matches nothing
      here.
    * the exact ``(server, tool)`` pair is in :data:`_FIRST_PARTY_READ_ONLY_MCP_TOOLS`,
      compared byte for byte: ``memory_recall`` on any server but
      :data:`CORE_MCP_SERVER` is some other server's tool and stays unproven, as
      does a case or spacing variant of either half.

    What this cannot see, like its built-in sibling: a backend that stamps a
    server name the transport did not verify. The provenance flag proves the pair
    came from the frame this client parsed, and the stamping contract belongs to
    the harness.
    """
    if not mcp_identity_trusted:
        return False
    if not mcp_server_name or not mcp_tool_name:
        return False
    return (mcp_server_name, mcp_tool_name) in _FIRST_PARTY_READ_ONLY_MCP_TOOLS


def _is_harness_read_only_builtin(harness_builtin_tool: str, mcp_server_name: str) -> bool:
    """True when a claude call's adapter-stamped name maps to a read-only BUILT-IN.

    ``harness_builtin_tool`` is filled only from the ``_meta.claudeCode.toolName``
    claude-agent-acp stamped on the call's own tool_call frame
    (``AcpEvent.harness_builtin_tool``), never from the permission payload or the
    title. That name is the tool claude-agent-acp runs, so a write tool cannot
    arrive under a read tool's name. A call with an MCP server behind it fails closed.
    """
    if mcp_server_name:
        return False
    return harness_builtin_tool in _HOST_READ_ONLY_BUILTIN_TOOLS


def _is_deepseek_read_only_builtin(
    deepseek_tool_name: str, mcp_server_name: str, raw_params: object
) -> bool:
    """True when a DeepSeek Harness call is one of its read built-ins, with its target named.

    ``deepseek_tool_name`` is filled only from the name the call's own tool_call
    frame stated (``AcpEvent.deepseek_tool_name``), never from the permission
    payload. dsh dispatches the call to the tool registered under that name and
    prefixes every MCP tool ``mcp__<server>__``, so a bare ``read`` is its own file
    read. The call must also name what it reads (``DEEPSEEK_READ_ONLY_TOOLS``) as an
    ABSOLUTE path, ``~`` allowed: dsh resolves a missing ``path`` (``grep``, ``glob``)
    or a relative one against the session's work dir, while the sensitive-path and
    ``filesystem.read`` checks resolve a relative path against the gateway's own, so
    a ``../`` spelling of a guarded file would pass them. A call with an MCP server
    behind it fails closed.
    """
    entry = DEEPSEEK_READ_ONLY_TOOLS.get(deepseek_tool_name)
    if mcp_server_name or entry is None:
        return False
    policy_name, target_param, _owner = entry
    target = raw_params.get(target_param) if isinstance(raw_params, dict) else None
    if not isinstance(target, str) or not os.path.isabs(os.path.expanduser(target)):
        return False
    return policy_name in _HOST_READ_ONLY_BUILTIN_TOOLS


def _cu_read_only_auto_approve(
    mcp_tool_name: str, mcp_server_name: str, *, mcp_identity_trusted: bool
) -> bool:
    """True when the host-trusted identity names a computer-use OBSERVATION tool and
    the feature is on.

    ``computer_list_apps`` and ``computer_get_state``. All of this must hold:

    * the pair is host-trusted, by the rule of
      :func:`_is_first_party_read_only_mcp_tool`, and names :data:`CU_MCP_SERVER`.
      Never the title, which the model may author, nor the ACP ``kind``: KAS stamps
      ``other`` on every MCP call and none on its permission request, kiro-cli stamps
      none, and codex stamps ``execute``;
    * the tool is classified ``observe`` by the code-owned table in
      ``platform/governance.py``, the single source of truth;
    * the keystone primary enable says the feature is on.

    Fail-CLOSED (False on any error): failing to auto-approve merely falls through
    to interactive approval, which is the safe direction.
    """
    if not mcp_identity_trusted or mcp_server_name != CU_MCP_SERVER:
        return False
    if CU_CLASS_OBSERVE not in computer_use_action_classes(mcp_tool_name):
        return False
    try:
        # Deferred deliberately: ``enable_state`` imports ``config.loader``, which
        # hooks.py keeps OFF its module import path (the loader fires the data-home
        # migration and pulls the whole config stack). Reached only after the
        # cheap identity + class tests above, so an ungoverned host with no
        # computer-use traffic never pays for it.
        from kiro_crew.computer_use import enable_state

        return enable_state.is_enabled()
    except Exception:
        logger.debug("computer-use enable-state probe failed", exc_info=True)
        return False


def _app_owns_mcp_server(mcp_server_name: str, app: str) -> bool:
    """True when *mcp_server_name* is *app*'s OWN app-scoped MCP server.

    App-declared MCP servers are registered under the ``<app>:<server>`` key
    (``apps/bridges_agents.py`` ``_own_mcp_servers``), so the owning app is the segment
    before the first ``:``.  ``mcp_server_name`` is the trusted, NON-model-authored
    identity from ``_meta.kiro.mcpServerName`` (``AcpEvent.mcp_server_name``) —
    NOT the LLM-authored display title — so a forged shell/host title cannot spoof
    a match: kiro-cli leaves ``mcp_server_name`` empty for non-MCP tools, and an
    empty value fails closed here.  Comparison is case-insensitive to mirror the
    governance MCP matcher.  Returns ``False`` for a blank ``app`` (an ordinary
    user/host turn carries no app identity) and for any server name that is not
    ``<app>:``-prefixed (host/managed servers such as ``kirocrew-cron`` never
    match).
    """
    if not app or not mcp_server_name:
        return False
    owning_app, sep, _rest = mcp_server_name.partition(":")
    return bool(sep) and owning_app.casefold() == app.casefold()


def set_builtin_app_mcp_servers(names: Iterable[str]) -> None:
    """Install the set of shipped-manifest-declared ``<app>:<server>`` names.

    Called at gateway boot, and after every app lifecycle or trust change, with
    the names from
    ``apps.execution.builtin_app_mcp_servers`` (which enumerates the same
    immutable manifest sources as ``builtin_app_names``) and the adopted servers
    ``apps.builtin_adoption_gate`` keeps (each one a shipped manifest declares,
    launched as adoption carried it, under the pin's repository trust).
    Dependency-inverted
    like ``set_builtin_app_names`` so ``hooks`` never imports ``apps`` and the
    gate never touches the filesystem. Idempotent; a later call replaces the set.
    """
    global _BUILTIN_APP_MCP_SERVERS
    _BUILTIN_APP_MCP_SERVERS = frozenset(n.casefold() for n in names if isinstance(n, str) and n)


def _is_declared_builtin_mcp_server(mcp_server_name: str) -> bool:
    """True when *mcp_server_name* is a server a shipped builtin manifest declares.

    Pure in-memory, case-insensitive membership test against
    ``_BUILTIN_APP_MCP_SERVERS`` (warmed off the loop from immutable manifests). The
    app-own-server auto-approve requires this in addition to prefix ownership so
    a ``<app>:``-prefixed entry the app never declared (e.g. one injected into
    the mutable global MCP config) cannot win an auto-approval. Fail-closed
    before the set is warmed.
    """
    return bool(mcp_server_name) and mcp_server_name.casefold() in _BUILTIN_APP_MCP_SERVERS


def set_builtin_app_names(names: Iterable[str]) -> None:
    """Install the set of first-party (builtin) app names for the gate.

    Called at gateway boot, and after every app lifecycle or trust change, with the
    names discovered from the shipped
    manifests (``apps.execution.builtin_app_names``, which enumerates the same
    sources as ``shipped_builtin_app_root`` — core + the active edition) plus each
    former builtin whose adopted record keeps a server
    (``apps.builtin_adoption_gate``). The dependency is
    inverted on purpose — boot code (which already imports ``apps``) pushes the
    names in, so ``hooks`` never imports ``apps`` and the gate never touches the
    filesystem. Idempotent; a later call replaces the set.
    """
    global _BUILTIN_APP_NAMES
    _BUILTIN_APP_NAMES = frozenset(n.casefold() for n in names if isinstance(n, str) and n)


def _is_first_party_app(app: str) -> bool:
    """True when *app* is a shipped builtin (first-party gateway code).

    Only a BUILTIN app's MCP server is provably the gateway's own shipped code (a
    former builtin adopted from its pin keeps it under the operator's grant to the
    pinned repository, ``apps.builtin_adoption_gate``), so only then does the
    app-own-server auto-approve's justification — "the
    server is the app's own declared code and only touches the app's own data,
    never a host surface" — actually hold.  A THIRD-PARTY installed app's server
    is arbitrary operator-installed code whose internals the PreToolUse gate
    cannot see (it reads files with plain OS syscalls in its own process, which
    the gate never observes), so its own-server calls are NOT blanket
    auto-approved here — they still surface for interactive approval / governance.
    What bounds a server's internal behavior is the OS sandbox it runs under plus
    the third-party install/admission gate, not this UX auto-approve.

    Pure in-memory lookup against ``_BUILTIN_APP_NAMES`` (populated at boot from
    immutable shipped-manifest provenance) — NO filesystem I/O on the event loop.
    Fail-closed before the set is warmed.
    """
    return bool(app) and app.casefold() in _BUILTIN_APP_NAMES


def set_builtin_app_agents(mapping: "Mapping[str, str]") -> None:
    """Install the agent → owning-builtin-app map for the gate.

    Called beside the two sets (``builtin_adoption_gate.publish_gate_app_trust``)
    with ``apps.execution.builtin_app_agents()`` —
    derived only from shipped manifests whose install is builtin-owned (or adopted
    from its pin with a kept server or with agent tools its wheel copy declares,
    ``apps.builtin_adoption_gate``; once a release deleted that copy, the agent
    names its pin row froze), with
    ambiguous names already dropped. Dependency-inverted like
    ``set_builtin_app_names`` so ``hooks`` never imports ``apps``. Idempotent; a
    later call replaces the map.
    """
    global _BUILTIN_APP_AGENTS
    _BUILTIN_APP_AGENTS = {
        agent.casefold(): app
        for agent, app in mapping.items()
        if isinstance(agent, str) and agent and isinstance(app, str) and app
    }


def _builtin_app_for_agent(resolved_agent: str) -> str:
    """The builtin app that SHIPS *resolved_agent*, or ``""`` when none provably does.

    Recovers an app identity for a slot whose ``_app`` is empty. ``Slot._app``
    comes from the request's AUTHENTICATED app scope, so a builtin app whose UI
    is not an app iframe — e.g. an Electron window that authenticates with the
    dashboard session cookie — binds its slot with NO app identity, and its
    calls to its OWN MCP server never satisfy the gate's app-own-server tier
    (``_tier_app_own_server``; ``_app_owns_mcp_server`` returns False for a
    blank app).

    The argument MUST be the RESOLVED agent (what actually served the turn, i.e.
    ``AcpClient._agent`` / ``read_effective_agent``), never ``Slot.agent``. The
    slot's agent is an ALIAS that ``resolve_agent_bindings`` maps to a concrete
    kiro agent before dispatch — a slot set to ``default`` can be served by
    ``kirocrew`` — so an alias NAMED after a builtin's agent would otherwise lend
    that app's identity to a different runtime agent entirely. Keying on the
    resolved id makes the grant follow what ran, matching the precedence
    ``read_effective_agent`` already establishes for usage attribution. The map
    itself is built solely from IMMUTABLE shipped manifests, so nothing the
    client sent decides which app an agent belongs to.

    Used ONLY to satisfy the app-own-server auto-approve and the app-own-tools
    one (``apps.own_agent_tools.gate_grants``, which also needs the run's own app
    stamp to name the same app). Deliberately NOT
    written back to ``Slot._app``: that field also drives app ISOLATION (which
    app may delete or retitle a slot), so marking a dashboard-created slot
    app-owned would widen those checks. Pure in-memory lookup; fail-closed before
    the map is warmed and for an empty resolved agent.
    """
    return _BUILTIN_APP_AGENTS.get(resolved_agent.casefold(), "") if resolved_agent else ""


def mcp_identity_ref(mcp_server_name: str, mcp_tool_name: str) -> str:
    """The canonical MCP reference governance is asked about, or ``""``.

    Composes the trusted fields straight into the ``@server`` / ``@server/tool``
    form :func:`_match_mcp` documents, instead of encoding them into an
    ``mcp__<server>__<tool>`` title and having the parser split it back apart.
    That round trip is lossy in one direction: the split takes the LAST ``__``,
    so any tool name containing ``__`` re-parses into a different server and
    tool, and a per-tool ceiling written against the real identity stops binding.
    Composing the reference directly cannot mis-split, because the segments are
    joined by ``/`` and neither an MCP server nor an MCP tool name contains one.

    A server with no proven tool yields the server-level ``@server``: a
    ``@server`` rule covers every tool under it, while a ``@server/tool`` rule
    does not match it, so an unproven tool is never denied by a rule naming a
    specific one.
    """
    if not mcp_server_name:
        return ""
    if not mcp_tool_name:
        return f"@{mcp_server_name}"
    return f"@{mcp_server_name}/{mcp_tool_name}"


def mcp_deny_refs(call: ToolCall, normalized: str) -> list[str]:
    """The spellings of *call*'s MCP identity the ``mcp-auto-deny`` tier matches:
    ``@server/tool``, ``Running: @server/tool`` and the bare ``@server``.

    The identity is the ``_meta.kiro`` server/tool pair when the call carries one
    (verified or not). A call with no server is read from the two places a harness
    that sends no ``_meta.kiro`` (claude) names its MCP tool as
    ``mcp__<server>__<tool>``: its title without the display prefix (*normalized*),
    and the name its ``tool_call`` frame stated (:attr:`ToolCall.stated_mcp_name`),
    which is all that keeps the name once the title reads ``<server>: <tool>``.
    Each goes through ``mcp_title_to_ref``, the last-``__`` split the governance
    ceilings use, and a rule on either denies. This reading feeds that deny and
    nothing else: the title is agent-influenced and the split is a guess, so no
    grant tier ever sees it.
    """
    if call.mcp_server:
        tool_ref = mcp_identity_ref(call.mcp_server, call.mcp_tool)
        identities = [(tool_ref, mcp_identity_ref(call.mcp_server, ""))]
    else:
        tool_refs = [
            mcp_title_to_ref(name)
            for name in dict.fromkeys((normalized, call.stated_mcp_name))
            if name.startswith("mcp__")
        ]
        identities = [(ref, ref.partition("/")[0]) for ref in tool_refs]
    return [
        ref
        for tool_ref, server_ref in identities
        if server_ref != "@"
        for ref in (tool_ref, f"Running: {tool_ref}", server_ref)
    ]


def stated_mcp_name(event: object) -> str:
    """The ``mcp__<server>__<tool>`` name the harness stated for the call, or ``""``.

    Read from ``harness_tool_id``, the name the harness itself stamped on the
    preceding ``tool_call`` frame (claude: ``claude#mcp__srv__tool``), never from
    the title. Any other stated name, and an id no harness table qualifies, is ``""``.
    """
    # Imported at call time, as in ``proven_fetch_url``.
    from kiro_crew.agent_sdk import harness_id_tool_name

    name = harness_id_tool_name(_plain_str(getattr(event, "harness_tool_id", "")))
    return name if name.startswith("mcp__") else ""


def names_subagent_tool(event: object) -> bool:
    """Whether the engine or adapter named the call its backend's own sub-agent tool.

    Read from the stated identity only, never the title: the ``_meta`` tool name of
    a built-in under a kiro-cli spelling of ``use_subagent`` (kiro-cli's
    ``subagent``), KAS's own ``toolId`` for either of its sub-agent tools
    (``invoke_sub_agent``, or a per-agent ``subagent_<id>``), or a
    ``<backend>#<tool>`` id that backend's table lists under ``use_subagent``
    (MiMo Code's ``actor``).
    """
    # Imported at call time, as in ``proven_fetch_url``.
    from kiro_crew.agent_sdk import is_harness_subagent
    from kiro_crew.platform.tool_names import (
        KAS_TOOL_FAMILY_BY_KIRO_CLI_NAME,
        KIRO_CLI_TOOL_SPELLINGS,
    )

    name = _plain_str(getattr(event, "tool_name", ""))
    if not getattr(event, "mcp_server_name", "") and (
        KIRO_CLI_TOOL_SPELLINGS.get(name, name) == "use_subagent"
    ):
        return True
    tool_id = _plain_str(getattr(event, "harness_tool_id", ""))
    # KAS's per-agent spelling, as ``acp.kas_subagent_targets._PER_AGENT_TOOL_PREFIXES``
    # lists it; hook_runtime may not import ``kiro_crew.acp``.
    if getattr(event, "kas_builtin_ids", False) is True and (
        tool_id in KAS_TOOL_FAMILY_BY_KIRO_CLI_NAME["use_subagent"]
        or tool_id.startswith("subagent_")
    ):
        return True
    return is_harness_subagent(tool_id)


def proven_fetch_url(event: object) -> str:
    """The URL a proven web-fetch call opens over the network, or ``""``.

    Proven by ``harness_tool_id``, the name the harness itself stamped on the
    preceding ``tool_call`` frame (claude: ``claude#WebFetch``), never by this
    frame's ``tool_kind``, which the payload can forge (Antigravity alone names an
    unnamed call from its kind, ``ANTIGRAVITY_TOOL_ID_BY_KIND``); no table row
    names an MCP tool. The URL is the trusted params' ``url``, and only a whole
    ``http(s)`` URL with a host.
    On any other tool a URL-shaped string is still a path to resolve:
    ``https://.aws/credentials`` reaches a credential file through a planted
    ``https:`` link.
    """
    # Imported at call time: an owner's own imports are inert for its functions
    # (:mod:`kiro_crew.hook_runtime`), and the ``hooks`` facade does not import the SDK.
    from kiro_crew.agent_sdk import is_harness_web_fetch

    if not is_harness_web_fetch(_plain_str(getattr(event, "harness_tool_id", ""))):
        return ""
    if getattr(event, "raw_params_trusted", False) is not True:
        return ""
    params = getattr(event, "raw_tool_params", None)
    url = params.get("url") if isinstance(params, dict) else None
    if not isinstance(url, str):
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    return url if parts.scheme in ("http", "https") and parts.hostname else ""


def is_fetch_url_text(text: str, fetch_url: str) -> bool:
    """*text* is the proven fetch URL, or the ``Fetch <url>`` title claude gives it."""
    return bool(fetch_url) and text in (fetch_url, f"Fetch {fetch_url}")


def title_is_trusted_mcp_identity(
    title: str,
    mcp_server_name: str,
    mcp_tool_name: str,
    *,
    mcp_identity_trusted: bool,
) -> bool:
    """*title* is exactly the call's own verified MCP identity, not a path.

    The sensitive-path tier reads a string as a filename. A permission title
    that is the exact ``@server/tool`` reference of the call's OWN verified
    identity (:func:`mcp_identity_ref`) names a tool, not a file: the
    identity comes from the client's provenance-verified ``_meta.kiro`` parse,
    and the title must equal it byte for byte, so a title that carries anything
    else -- a path, a path-shaped description -- stays gated. The tool's
    arguments are judged on their own tiers either way; only this one string,
    which can name nothing but the tool, is spared the resolver round trip that
    refused it as a "path" under resolver load.

    The exemption is the one exact ``@server/tool`` reference
    :func:`mcp_identity_ref` builds for this call's PROVEN identity, nothing
    wider. The tool must be proven (``mcp_tool_name`` non-empty): a bare
    ``@server`` title -- whether the tool is known (where it names a broader
    thing than the specific tool that ran) or genuinely unproven (where the
    identity itself is incomplete) -- is NOT this call's own exact identity and
    stays path-gated. Over-refusing an unverified or incomplete title is the
    safe failure; the arguments are judged on their own tiers regardless.

    Fail-closed: an unverified identity, an empty server, an empty tool, or a
    segment holding a separator (which :func:`mcp_identity_ref` documents cannot
    occur, and would make the reference path-shaped) never matches.
    """
    if not (mcp_identity_trusted and mcp_server_name and mcp_tool_name and title):
        return False
    if any(sep in seg for seg in (mcp_server_name, mcp_tool_name) for sep in ("/", "\\")):
        return False
    return title == mcp_identity_ref(mcp_server_name, mcp_tool_name)


def _note_title_only_grant_pattern(pattern: str, identity_ref: str) -> None:
    """Log once that an ``auto_approve_tools`` pattern matches only the title.

    For an MCP call with a verified identity the grant is keyed on
    ``@server/tool``, so a pattern written against the agent-authored title
    (a ``description``, or a title that does not spell the identity) stops
    granting. The visible symptom is an approval card, which on an unattended
    surface nobody answers; this line is the breadcrumb that connects the card
    to the pattern and names the rewrite.
    """
    key = (pattern, identity_ref)
    if key in _TITLE_ONLY_GRANT_NOTED:
        return
    if len(_TITLE_ONLY_GRANT_NOTED) >= _TITLE_ONLY_GRANT_NOTED_CAP:
        _TITLE_ONLY_GRANT_NOTED.clear()
    _TITLE_ONLY_GRANT_NOTED.add(key)
    logger.warning(
        "auto_approve_tools pattern %r matches this call's title but not its verified MCP "
        "identity %s; for an MCP call the grant is keyed on the identity, so the call falls "
        "to interactive approval. Rewrite the pattern as %r (or 'Running: %s').",
        pattern,
        identity_ref,
        identity_ref,
        identity_ref,
    )


def identity_grant_covers_child(result: ToolHookResult, event: object) -> bool:
    """True when a hook auto-approve may stand for a LOW-FIDELITY child request.

    A backend-subagent permission event whose arguments are unverified is
    normally downgraded past every hook auto-approve, because those grants read
    the agent-authored title. The one exception is a grant the hook decided by
    the call's VERIFIED MCP identity (``ToolHookResult.identity_grant``) for an
    event whose own identity verified (``AcpEvent.child_mcp_identity_trusted``):
    both sides of that match are the same ``_meta.kiro`` server/tool pair the
    client cached from the tool_call frame, so nothing the agent authors
    reaches the decision. It is also the user's NARROW grant — they allowed
    this tool — where session trust-all or YOLO would allow every tool the
    child calls. The dashboard runner and the subagent manager both consult
    this so the two consumers cannot drift on the rule.
    """
    return bool(
        result.action == TOOL_AUTO_APPROVE
        and result.identity_grant
        and getattr(event, "child_mcp_identity_trusted", False)
    )


def _normalize_tool_name(tool_name: str) -> str:
    """Strip display prefixes so hook patterns match the actual tool/command name."""
    for prefix in _TOOL_TITLE_PREFIXES:
        if tool_name.startswith(prefix):
            return tool_name[len(prefix) :]
    return tool_name


def untruncated_shell_title(tool_name: str, command: str | None) -> str:
    """The title the deny tiers judge for a call whose raw *command* is known.

    kiro-cli titles a shell call ``Running: <command>`` and cuts a long command
    to its first 197 characters plus ``...``. The cut lands wherever character
    197 falls, and a structural rule reads the end of what is left as the end of
    the command: a push whose branch starts past the cut, its title ending
    inside a ``--force-with-lease`` value, reads as a push that names no branch,
    and the git-publish floor refuses a push that names one.

    Only a cut-shaped title is rebuilt: without its display prefix it must be a
    non-empty leading slice of *command*, shorter than *command*, followed by
    ``...``. The slice length is not pinned to kiro-cli's 197, so a release that
    moves the cut does not silently bring the over-block back. Such a title is
    returned uncut -- the same display prefix followed by the whole command --
    so a long command is judged exactly as a short one already is, and the
    prefixed form still meets a deny glob written against it
    (``Running: git push*``). Every character the cut title shows is in the
    command, which the tiers judge anyway, so the only verdict the rebuild
    removes is one that the cut's own end earns. The callers also judge the
    title as sent, by the operator's own rules only
    (``HookManager.operator_denied_regexes``), since an operator may have
    written a rule against exactly the cut text kiro-cli displayed.

    Every other title is returned unchanged and keeps its own verdict, including
    one that begins the command without the marker (a model-authored
    ``terraform apply`` over ``terraform apply -auto-approve``) and a slice
    taken from anywhere but the start: judging it verbatim is what keeps a
    dangerous title from hiding behind a benign command and keeps a rule that
    matches the title alone firing. Without a recovered *command* -- a non-shell
    tool, whose identifier is the title -- the title is returned unchanged too.
    """
    if not command:
        return tool_name
    shown = _normalize_tool_name(tool_name)
    if not shown.endswith(_TITLE_TRUNCATION_MARKER):
        return tool_name
    kept = shown[: -len(_TITLE_TRUNCATION_MARKER)]
    if not kept or len(kept) >= len(command) or not command.startswith(kept):
        return tool_name
    display_prefix = tool_name[: len(tool_name) - len(shown)]
    return display_prefix + command


def _context_matches(matcher: str, mode: str, context: str) -> bool:
    """Match a hook's matcher against the user message context.

    Modes:
    - ``glob``: fnmatch glob pattern (default, backward-compatible).
    - ``regex``: bounded regex match (case-insensitive) — supports ``\\b``, ``|``, etc.
      Uses ``_bounded_pattern_search`` to prevent ReDoS: the match runs in a
      killable subprocess with a wall-clock timeout, so a catastrophic-backtracking
      pattern cannot freeze the gateway event loop.
    - ``contains``: pipe-delimited substrings, case-insensitive OR.
    """
    if mode == "regex":
        # Prepend (?i) for the default case-insensitive behavior unless the
        # pattern already starts with a GLOBAL flag directive such as (?i).
        # Scoped groups only govern their own body: (?-i:foo)bar intentionally
        # still inherit the matcher default. Suppressing the prefix for every
        # scoped group accidentally made the suffix case-sensitive too.
        pattern = matcher if _has_global_inline_flags(matcher) else f"(?i){matcher}"
        # The context is a whole message or final answer, so it gets the
        # per-string cap rather than the tool-argument default; the child's
        # timeout still bounds a backtracking pattern.
        result = _bounded_pattern_search(pattern, context, max_value_len=_MCP_ARGS_MAX_STRING)
        if result is None:
            # Timeout, oversized, or invalid pattern — fail closed (no match)
            logger.warning("Hook regex matcher timed out or invalid: %s", matcher[:80])
            return False
        return result
    elif mode == "contains":
        ctx_lower = context.lower()
        return any(term.strip().lower() in ctx_lower for term in matcher.split("|") if term.strip())
    else:
        # Default: glob (fnmatch)
        return fnmatch.fnmatch(context.lower(), matcher.lower())


def _tool_matches(pattern: str, tool_name: str) -> bool:
    """Match a tool pattern against a tool name.

    Supports: exact, ``prefix*``, ``*suffix``, ``*contains*``, ``*`` (all).
    Case-insensitive.
    """
    if pattern == "*":
        return True
    return fnmatch.fnmatch(tool_name.lower(), pattern.lower())


def _grant_matches(pattern: str, tool_name: str) -> bool:
    """Match an ``auto_approve_tools`` grant the way :func:`_tool_matches` does,
    except that ``/`` and ``\\`` stay different characters.

    ``fnmatchcase`` on lowered strings, not ``fnmatch``: on Windows ``fnmatch``
    runs ``ntpath.normcase``, which also folds ``/`` into ``\\``, so a grant for
    ``Running: del /q foo`` would approve ``Running: del \\q foo``. Deny and
    confirm lists keep :func:`_tool_matches`; folding there only denies or asks
    more.
    """
    if pattern == "*":
        return True
    return fnmatch.fnmatchcase(tool_name.lower(), pattern.lower())


def _hook_matcher_alternatives(matcher: str) -> list[str]:
    """The patterns a PreToolUse/PostToolUse hook's tool *matcher* stands for.

    The whole matcher comes first, so a call titled with the same text (the shell
    command ``ls|wc``) still meets it. Between plain tool names, ``|`` adds each
    name as well: ``fs_write|execute_bash`` also stands for both tools. A matcher
    holding a glob character or a space is not split: its parts would meet calls
    its author never named (``*|sh*`` would hold ``*``).
    """
    if "|" not in matcher or any(ch in matcher for ch in " *?["):
        return [matcher]
    return [matcher, *(alt for alt in matcher.split("|") if alt)]


def _hook_tool_matches(matcher: str, tool_name: str) -> bool:
    """Whether one of *matcher*'s alternatives (:func:`_hook_matcher_alternatives`)
    meets *tool_name*. Approve, deny and confirm patterns keep :func:`_tool_matches`:
    there a ``|`` meaning would widen a saved pattern.
    """
    return any(_tool_matches(alt, tool_name) for alt in _hook_matcher_alternatives(matcher))


def _hook_tool_regex_matches(pattern: str, tool_id: str) -> bool:
    """Whether the regex *pattern* finds a match in *tool_id*, the call's stated tool id.

    ``re.search`` semantics, case-sensitive, as the engine tests a hook file's
    matcher. Run by :func:`_bounded_pattern_search`, the bounded child
    :func:`_context_matches` also uses, so a pattern past its length cap, an invalid
    one or one that does not finish in time counts as no match and the hook does not
    run; that is logged, and handed to a dashboard chat's ``_unevaluated_tool_regexes``
    so the chat says so. Completed answers are kept in ``_tool_regex_cache`` per
    ``(pattern, tool_id)``, so a repeated pair starts no child.
    """
    key = (pattern, tool_id)
    with _tool_regex_cache_lock:
        cached = _tool_regex_cache.get(key)
        if cached is not None:
            _tool_regex_cache.move_to_end(key)
            return cached
    found = _bounded_pattern_search(pattern, tool_id)
    if found is None:
        logger.warning("Hook regex tool matcher could not be evaluated: %s", pattern[:80])
        unevaluated = _unevaluated_tool_regexes.get()
        if unevaluated is not None:
            unevaluated.append(pattern)
        return False
    with _tool_regex_cache_lock:
        _tool_regex_cache[key] = found
        _tool_regex_cache.move_to_end(key)
        while len(_tool_regex_cache) > _TOOL_REGEX_CACHE_MAX:
            _tool_regex_cache.popitem(last=False)
    return found


def _has_global_inline_flags(pattern: str) -> bool:
    """True when *pattern* starts with a global Python flag directive."""
    return _GLOBAL_INLINE_FLAGS_RE.match(pattern) is not None
