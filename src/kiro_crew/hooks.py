"""Config-driven hook system for KiroCrew's message pipeline.

Hooks intercept messages and tool calls based on rules in config.json.
Supports declarative rules and executable script hooks with timeout/sandboxing.
"""

from __future__ import annotations

# Imports the owners read rather than this module's own body: every function they
# define runs on these globals (see :mod:`kiro_crew.hook_runtime`), so a name dropped
# here is a NameError on the moved line, not an unused import. Tests swap ``hooks.os``
# and ``hooks.sys`` wholesale to simulate Windows and macOS, which works only while the
# whole call graph reads them from here.
import asyncio  # noqa: F401 - read by the owners
import contextlib  # noqa: F401 - read by the owners
import copy  # noqa: F401 - read by the owners
import errno  # noqa: F401 - read by the owners
import fnmatch  # noqa: F401 - read by the owners
import functools  # noqa: F401 - read by the owners
import hashlib as _hashlib  # noqa: F401 - read by the owners
import json  # noqa: F401 - read by the owners
import logging
import ntpath  # noqa: F401 - read by the owners
import os
import re
import stat as _stat  # noqa: F401 - read by the owners
import sys  # noqa: F401 - read by the owners
import tempfile  # noqa: F401 - read by the owners
import threading  # noqa: F401 - read by the owners
import time  # noqa: F401 - read by the owners
import uuid
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence  # noqa: F401
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from dataclasses import replace as dataclasses_replace  # noqa: F401 - owners read it
from pathlib import Path
from typing import Any, Literal, NamedTuple  # noqa: F401
from urllib.parse import urlsplit  # noqa: F401 - read by the owners

from kiro_crew import jsonl_util, pinned_fs, platform_compat, security, webhooks  # noqa: F401
from kiro_crew._facade_compose import compose as _facade_compose
from kiro_crew._facade_compose import rebind as _facade_rebind

# The xattr ACL-carry policy is shared with atomic_write.atomic_write: both
# install a fresh inode and must reproduce the source's access controls or
# refuse. atomic_write is a leaf module (imported here transitively already via
# platform_compat), so importing these from there keeps one spelling of the
# policy without a cycle.
from kiro_crew.atomic_write import (  # noqa: F401 - read by the pinned_writes owner
    _XATTR_UNSUPPORTED_ERRNOS,
    _is_access_control_xattr,
    _should_carry_xattr,
    read_bytes_with_retry,
    replace_with_retry_checked,
)
from kiro_crew.bounded_read import bounded_read  # noqa: F401 - read by the two read owners
from kiro_crew.config import paths as _config_paths

# ``_coerce_bool`` reads a hand-edited bool without the ``bool("false")`` trap;
# one copy, owned with the other config field coercers. Re-exported here because
# ``dashboard/handlers/security.py`` imports it from this module.
from kiro_crew.config.fields import _coerce_bool  # noqa: F401

# The owners the hook subsystem's rules live in, and the names they define. Every
# one is re-exported here unchanged: ``kiro_crew.hooks`` is the import path and the
# patch surface for all of them, and ``compose`` at the foot of this module runs each
# of their functions on these globals. See :mod:`kiro_crew.hook_runtime`.
from kiro_crew.hook_runtime import denied_commands as _owner_denied_commands
from kiro_crew.hook_runtime import descriptor_identity as _owner_descriptor_identity
from kiro_crew.hook_runtime import fire_gates as _owner_fire_gates
from kiro_crew.hook_runtime import gate_spec_tiers as _owner_gate_spec_tiers
from kiro_crew.hook_runtime import gate_table as _owner_gate_table
from kiro_crew.hook_runtime import gate_tiers as _owner_gate_tiers
from kiro_crew.hook_runtime import governance_gate as _owner_governance_gate
from kiro_crew.hook_runtime import hook_dispatch as _owner_hook_dispatch
from kiro_crew.hook_runtime import hook_manager as _owner_hook_manager
from kiro_crew.hook_runtime import hook_types as _owner_hook_types
from kiro_crew.hook_runtime import internal_reads as _owner_internal_reads
from kiro_crew.hook_runtime import pinned_writes as _owner_pinned_writes
from kiro_crew.hook_runtime import safe_reads as _owner_safe_reads
from kiro_crew.hook_runtime import script_hooks as _owner_script_hooks
from kiro_crew.hook_runtime import script_validation as _owner_script_validation
from kiro_crew.hook_runtime import search_targets as _owner_search_targets
from kiro_crew.hook_runtime import stream_caps as _owner_stream_caps
from kiro_crew.hook_runtime import tool_identity as _owner_tool_identity
from kiro_crew.hook_runtime import windows_paths as _owner_windows_paths
from kiro_crew.hook_runtime.denied_commands import (  # noqa: F401
    _governance_pinned_command_ids,
    _last_good_rules,
    _publish_denied_state,
    _read_denied_commands_state,
    effective_denied_regexes_from_config,
    hooks_config_from_config_dict,
    load_denied_commands_state,
    owner_enabled_builtin_ids,
    record_denied_state_save,
    resolve_denied_notes,
    resolve_effective_denied_regexes,
    splice_denied_commands,
)
from kiro_crew.hook_runtime.descriptor_identity import (  # noqa: F401
    _darwin_case_alias_matches,
    _hardlink_alias_matches,
    _opened_file_matches_validated_path,
    _opened_path_within_root,
    _validated_name_holds,
)
from kiro_crew.hook_runtime.fire_gates import _fire_gates, _shell_deny_reason  # noqa: F401
from kiro_crew.hook_runtime.gate_spec_tiers import (  # noqa: F401
    _command_is_read_only,
    _command_matches_any,
    _is_spec_write_call,
    _spec_builtin_names,
    _spec_command_composed,
    _spec_command_granted,
    _spec_read_granted,
    _spec_write_granted,
    _tier_spec_builtin_grant,
    _tier_spec_denies,
    _tier_spec_shell_allowlist,
    _tier_spec_unjudged_denies,
    _tier_spec_write_allowlist,
    _write_target_uncovered,
    grant_spec_builtin,
)
from kiro_crew.hook_runtime.gate_table import gate_tier_problems, shell_rules  # noqa: F401

# compose() runs the gate tiers on this module's globals, so every helper a tier
# calls (``_operator_confirms`` for the operator-grants tier included) must be
# bound here, not only in its owner.
from kiro_crew.hook_runtime.gate_tiers import (  # noqa: F401
    GateFacts,
    _operator_confirms,
    _quiet_end_is_crews,
    _rule_exfil,
    _rule_sensitive_bash,
    _rule_sensitive_path,
    _tier_app_own_server,
    _tier_batch_guard_grant,
    _tier_deny_rules,
    _tier_desktop_drawing,
    _tier_governance,
    _tier_mcp_auto_deny,
    _tier_operator_grants,
    _tier_param_paths,
    _tier_quiet_end,
    _tier_read_only,
    _tier_search_target,
    _tier_targets,
    _tier_unverifiable_shell,
    _tier_write_protected,
)
from kiro_crew.hook_runtime.governance_gate import (  # noqa: F401
    _audit_governance,
    _audit_governance_hook_decision,
    _governance_denial,
    _script_hooks_capability_denied,
    _spawn_policy_denial,
)
from kiro_crew.hook_runtime.hook_dispatch import (  # noqa: F401
    _lane_dispatch_is_permitted,
    _run_one_lane_hook,
    _session_lane_matcher_context,
    _status_tag_ids,
    dispatch_session_lane_changed_bulk,
    fire_tool_hooks,
    get_global_hook_store,
    hook_tool_input,
    permission_pre_tool_block,
    persisted_hook_store,
    pre_tool_match_names,
    set_global_hook_store,
)
from kiro_crew.hook_runtime.hook_manager import (  # noqa: F401
    HookManager,
    _fail_closed_on_gate_crash,
)
from kiro_crew.hook_runtime.hook_types import (  # noqa: F401
    AutoReplyHook,
    ContextRule,
    HookResult,
    HooksConfig,
    ToolHookResult,
    TransformHook,
    UserDeniedPattern,
)
from kiro_crew.hook_runtime.internal_reads import (  # noqa: F401
    _emit_internal_read_audit,
    emit_internal_read_audit,
    register_internal_read_path,
    safe_read_file_internal,
)
from kiro_crew.hook_runtime.pinned_writes import (  # noqa: F401
    _pinned_replace,
    safe_write_file_nolink,
    verified_replace_file_nolink,
)
from kiro_crew.hook_runtime.safe_reads import (  # noqa: F401
    PathDecline,
    _identity_gate_path,
    _note_validated_read_refusal,
    _own_realpath,
    open_file_nolink,
    safe_copy_file_nolink,
    safe_file_identity,
    safe_read_file,
    safe_read_file_bytes,
    safe_read_file_bytes_nolink,
    safe_read_file_bytes_with_identity,
    safe_read_prefix,
    screen_file_path,
    screen_windows_linked_ancestors,
    stat_identity,
    validate_file_path,
)
from kiro_crew.hook_runtime.script_hooks import (  # noqa: F401
    ScriptHookResult,
    ScriptHookStore,
    _apply_scope,
    _hook_path,
    _hook_subprocess_env,
    _script_hook_enabled_from,
    run_script_hook,
)
from kiro_crew.hook_runtime.script_validation import (  # noqa: F401
    _normalize_hook_timeout,
    validate_hook_fields,
)
from kiro_crew.hook_runtime.search_targets import (  # noqa: F401
    _encode_search_field,
    _expand_home_vars,
    _is_search_shaped,
    _normalize_search_path,
    _search_deny_target,
    _search_deny_targets,
)
from kiro_crew.hook_runtime.stream_caps import (  # noqa: F401
    _communicate_capped,
    _decode_capped,
    _read_capped_stream,
)
from kiro_crew.hook_runtime.tool_identity import (  # noqa: F401
    ToolCall,
    _allowlist_patterns,
    _app_owns_mcp_server,
    _builtin_app_for_agent,
    _builtin_paths_proven,
    _context_matches,
    _cu_read_only_auto_approve,
    _glob_pattern_leaves_root,
    _grant_matches,
    _granted_names,
    _granted_patterns,
    _has_global_inline_flags,
    _hook_matcher_alternatives,
    _hook_tool_matches,
    _hook_tool_regex_matches,
    _host_builtin_alias,
    _is_declared_builtin_mcp_server,
    _is_deepseek_read_only_builtin,
    _is_first_party_app,
    _is_first_party_read_only_mcp_tool,
    _is_harness_read_only_builtin,
    _is_host_file_read_builtin_call,
    _is_host_read_only_builtin,
    _is_host_search_builtin_call,
    _links_into_self,
    _names_opening_process,
    _normalize_tool_name,
    _note_title_only_grant_pattern,
    _on_session_drive,
    _plain_str,
    _resolved_folder,
    _search_root_anchored,
    _tool_matches,
    _TooManyClimbs,
    engine_path_refusal,
    event_is_spawn_run,
    governed_command,
    hook_gate_kwargs,
    identity_grant_covers_child,
    is_fetch_url_text,
    judged_shell_commands,
    mcp_deny_refs,
    mcp_identity_ref,
    names_subagent_tool,
    opening_process_refusal,
    proven_fetch_url,
    raw_shell_commands,
    read_only_builtin_paths_proven,
    set_builtin_app_agents,
    set_builtin_app_mcp_servers,
    set_builtin_app_names,
    stated_mcp_name,
    title_is_trusted_mcp_identity,
    untruncated_shell_title,
)
from kiro_crew.hook_runtime.windows_paths import (  # noqa: F401
    _command_words,
    _fold_extended_length_local,
    _is_representable_path,
    _mapped_drives,
    _mapped_shares,
    _normalize_windows_link_target,
    _share_of,
    _share_text,
    _unc_folder_holds,
    is_unc_shape,
    reads_unfamiliar_share,
    share_read_asks,
    share_read_needs_card,
    unc_probe_allowed,
    unc_root_refused,
)

# Canonical home of the descriptor-path primitive (Windows fail-closed branch
# included). The module-local alias is load-bearing: the gate helpers below
# call it through this module's global, which the seam tests monkeypatch to
# simulate a host where a descriptor's path cannot be read.
from kiro_crew.pinned_fs import fd_real_path as _fd_real_path  # noqa: F401
from kiro_crew.platform import current_context, redact_via_context  # noqa: F401
from kiro_crew.platform.governance import (  # noqa: F401  (read by hook_runtime owners)
    CU_CLASS_OBSERVE,
    CU_MCP_SERVER,
    _every_operation_names_a_path,
    computer_use_action_classes,
    mcp_title_to_ref,
)

# The bounded, depth-aware target-path walk lives one layer below both this
# module and governance (see the re-export note where the keystone consumers
# are defined). Imported here so ``hooks.TARGET_PATH_KEYS`` / ``hooks.TargetPaths``
# / ``hooks.target_paths`` (and the work caps) stay importable at their historic
# names; hooks keeps its HARD-DENY reading of ``TargetPaths.truncated``.
from kiro_crew.platform.spec_denied_grant import (  # noqa: F401  (read by tool_identity)
    SpecDeniedGrant,
    SpecParentLimits,
    as_parent_limits,
    as_spec_denied_grant,
)
from kiro_crew.platform.tool_names import (  # noqa: F401  (read by hook_runtime owners)
    DEEPSEEK_READ_ONLY_TOOLS,
    KIRO_TOOL_ALIASES,
    builtin_names,
    deepseek_policy_alias,
    policy_alias_split,
    policy_aliases,
)
from kiro_crew.platform.tool_paths import (  # noqa: F401  (re-exported for callers)
    _TARGET_PATH_MAX_NODES,
    _TARGET_PATH_MAX_PATHS,
    TARGET_PATH_KEYS,
    TargetPaths,
    edit_target_candidates,
    is_edit_call,
    target_paths,
)
from kiro_crew.security import (  # noqa: F401 - the path owners read these
    audit_bash_exfiltration,
    caller_canonicalised,
    canonical_path_refusal,
    gate_expands_spelling,
    is_sensitive_bash_command,
    is_sensitive_canonical_path,
    is_sensitive_path,
    is_sensitive_write_path,
    is_unverifiable_path_refusal,
    sensitive_path_refusal,
    sensitive_write_path_refusal,
)
from kiro_crew.security.paths_resolver import bounded_judgment  # noqa: F401
from kiro_crew.security.readonly_bash import (  # noqa: F401 - the owners read them
    command_invokes_git,
    is_read_only_bash,
)
from kiro_crew.sel import sel  # noqa: F401
from kiro_crew.session_directive import CORE_MCP_SERVER  # noqa: F401
from kiro_crew.validation import _MCP_ARGS_MAX_STRING, _bounded_pattern_search  # noqa: F401

logger = logging.getLogger(__name__)

#: Strong references to in-flight ``SessionLaneChanged`` dispatches. Without them
#: asyncio may collect a task mid-run, which would drop a hook silently rather than
#: noisily. Lives on the facade because owner functions run on these globals, so a
#: set defined in the owner would be written to a namespace nothing else reads.
_lane_dispatch_tasks: set[asyncio.Task] = set()

#: The reasons ``safe_read_file_bytes_nolink`` has already logged a refusal for, so
#: each is written once per process (``_note_validated_read_refusal``).
_VALIDATED_READ_REFUSALS_LOGGED: set[str] = set()


# ── Hook Results ──

# Message hook action constants (backward compat — prefer direct string comparison)
HOOK_PASSTHROUGH = "passthrough"
HOOK_REPLY = "reply"
HOOK_MODIFY = "modify"
HOOK_INJECT_CONTEXT = "inject_context"

# Tool hook action constants
TOOL_ALLOW = "allow"
TOOL_AUTO_APPROVE = "auto_approve"
TOOL_DENY = "deny"

# Script hook events (aligned with Kiro CLI)
HOOK_EVENT_AGENT_SPAWN = "AgentSpawn"
HOOK_EVENT_USER_PROMPT_SUBMIT = "UserPromptSubmit"
HOOK_EVENT_PRE_TOOL_USE = "PreToolUse"
HOOK_EVENT_POST_TOOL_USE = "PostToolUse"
HOOK_EVENT_STOP = "Stop"

HOOK_EVENT_SESSION_LANE_CHANGED = "SessionLaneChanged"

#: Notify-only approval events. ``ApprovalRequested`` fires once when the
#: approval card for a dashboard chat turn's own tool call starts waiting;
#: ``ApprovalDecided`` fires once when that card is answered or ends, always after
#: that prompt's ``ApprovalRequested`` run has finished. Neither can allow, deny or
#: delay anything: exit code and stdout are ignored and both run off the prompt's
#: path. Hooks-page only -- an agent spec or a ``~/.kiro/hooks`` file cannot name
#: them, so the decision that a spec hook may not use the engine's permission
#: trigger stands.
HOOK_EVENT_APPROVAL_REQUESTED = "ApprovalRequested"
HOOK_EVENT_APPROVAL_DECIDED = "ApprovalDecided"

#: The two events whose matcher is a TOOL matcher (on the tool's own name), like
#: ``PreToolUse`` and ``PostToolUse``.
HOOK_EVENTS_APPROVAL = (HOOK_EVENT_APPROVAL_REQUESTED, HOOK_EVENT_APPROVAL_DECIDED)

#: ``ApprovalDecided``'s ``decision`` values.
APPROVAL_DECISIONS = ("approved", "rejected", "expired")

#: The events the gateway itself fires. ``ScriptHookStore.fire`` has a call site
#: for each one, and ``steering-and-hooks.md`` documents their exit-code
#: contract. Membership here is what makes an event a *lifecycle* event.
HOOK_EVENTS = (
    HOOK_EVENT_AGENT_SPAWN,
    HOOK_EVENT_USER_PROMPT_SUBMIT,
    HOOK_EVENT_PRE_TOOL_USE,
    HOOK_EVENT_POST_TOOL_USE,
    HOOK_EVENT_STOP,
    HOOK_EVENT_SESSION_LANE_CHANGED,
    HOOK_EVENT_APPROVAL_REQUESTED,
    HOOK_EVENT_APPROVAL_DECIDED,
)

# Triggers a Kiro Agent session owns that the gateway has no lifecycle call site
# for. They are authorable and persisted, and NO EVENT FIRES ANY OF THEM: no call
# site fires one and no other reader consumes this tuple. That is why they are a
# separate tuple rather than new members of ``HOOK_EVENTS`` -- an event in that
# tuple carries a promise that something calls ``fire`` for it, and these carry
# none.
#
# "No event fires them" is not "the command cannot run": the dashboard's Test
# endpoint runs a STORED hook's command on demand and never consults this tuple
# (``handlers/hooks_scripts.py`` ``api_hook_test`` -> ``run_script_hook``), so Test works on
# one of these exactly as it does on a fired event.
#
# They are not equidistant from running, and a reader planning the delivery side
# needs the difference. A Kiro Agent requests hooks by trigger name over ACP from
# a fixed set of seven (``acp/kas_wire.py``'s ``ACP_HOOK_TRIGGERS``), and only
# ``preTaskExecution`` and ``postTaskExecution`` are in it; the file and manual
# triggers are absent, so a Kiro Agent does not ask for those four at all today.
#
# Where the six names come from, since no call site here fires them: each is the
# PascalCase rendering of a trigger name Kiro's own hook schema carries, so the
# delivery round maps a documented name rather than inventing one. Kiro documents
# both spellings of each -- the ``when.type`` name a legacy hook file uses, which
# is also the ACP spelling for the two above, and the standalone v1 hook-file
# trigger -- at kiro.dev/docs/ide/whats-new-v1/hooks:
#
#   preTaskExecution  -> PreTaskExec        postTaskExecution -> PostTaskExec
#   fileCreated       -> PostFileCreate     fileEdited        -> PostFileSave
#   fileDeleted       -> PostFileDelete     userTriggered     -> (none)
#
# Two consequences for the delivery round. It has two vocabularies to map, not
# one, and the names here match the left column. And the manual trigger is the
# furthest from arriving of the six: it has no v1 equivalent at all, so an
# existing manual hook stays runnable as a legacy one while a new one cannot be
# authored in that schema -- the Test button is its whole run path here.
HOOK_EVENT_PRE_TASK_EXECUTION = "PreTaskExecution"
HOOK_EVENT_POST_TASK_EXECUTION = "PostTaskExecution"
HOOK_EVENT_FILE_CREATED = "FileCreated"
HOOK_EVENT_FILE_EDITED = "FileEdited"
HOOK_EVENT_FILE_DELETED = "FileDeleted"
HOOK_EVENT_USER_TRIGGERED = "UserTriggered"

#: Every event nothing fires today, whatever the reason. The store reads this one
#: for the activation contract -- a hook created on any of these is stored switched
#: off -- because an armed-looking row that cannot run is the same defect either
#: way. The six honour a caller's explicit ``enabled: true``, because a Kiro Agent
#: can already ask for them, so that consent names a moment that exists.
HOOK_EVENTS_KAS_ONLY = (
    HOOK_EVENT_PRE_TASK_EXECUTION,
    HOOK_EVENT_POST_TASK_EXECUTION,
    HOOK_EVENT_FILE_CREATED,
    HOOK_EVENT_FILE_EDITED,
    HOOK_EVENT_FILE_DELETED,
    HOOK_EVENT_USER_TRIGGERED,
)

#: The subset a Kiro Agent session actually asks its client for. It requests
#: hooks by trigger name from a fixed set of seven, and only these two of the six
#: are in it -- so these wait on Kiro Crew answering that request, while the file
#: and manual triggers are not asked for at all. The dashboard marks the two
#: groups differently because the distance to running is different, and it reads
#: the split from here rather than restating it in copy.
HOOK_EVENTS_AGENT_REQUESTED = (
    HOOK_EVENT_PRE_TASK_EXECUTION,
    HOOK_EVENT_POST_TASK_EXECUTION,
)

#: Every event a hook may be authored against and persisted under. This is the
#: authoring vocabulary -- the dashboard form's options, the create/update
#: schemas, and the store's own load and save gates all read this set, so an
#: event absent from it is refused at authoring time and not loaded on reload.
#: Not ERASED, though: ``_load`` keeps such a row in ``_unparsed_hook_entries``
#: and ``_save`` writes it back, so a row stored under a name that later leaves
#: this set survives in ``hooks.json`` and runs again if the name returns.
HOOK_EVENTS_ALL = HOOK_EVENTS + HOOK_EVENTS_KAS_ONLY


#: A tag id reaches the matcher grammar only if it matches this. An allowlist rather
#: than a separator screen: refusing ``:`` and ``;`` alone would still admit
#: ``fnmatch`` metacharacters, and the grammar is consumed by ``fnmatch`` -- an id of
#: ``*`` would make the selector written for it match EVERY lane change and run that
#: tag's hook on sessions it was never registered for. ``.`` is admitted because
#: ``fnmatch`` treats it as a literal, so a hand-named ``in.review`` still reaches a
#: matcher. Lower-case only, because ``_context_matches`` folds case and an upper-case
#: id would otherwise admit two spellings of one token.
_TOKEN_ALLOWED = re.compile(r"\A[a-z0-9_.-]+\Z")


#: Every ``matcher_mode`` a script hook may be authored with; ``glob`` is the
#: default. ``validate_hook_fields`` refuses any other value at create and update,
#: as it refuses an unknown event, and ``ScriptHook.from_dict`` loads one already
#: on disk as ``glob``. The Hooks page's ``MATCHER_MODES`` and the create/update
#: schemas' allow-lists are pinned to this tuple by test.
HOOK_MATCHER_MODES = ("glob", "regex", "contains")


#: Set by :func:`uncounted_gate`; read by ``ToolHookResult._count`` and
#: ``_audit_governance``.
_GATE_UNCOUNTED: ContextVar[bool] = ContextVar("kirocrew_gate_uncounted", default=False)
#: The refusal of a call whose governance check raised on an unattended turn
#: (``hook_runtime.governance_gate``): no verdict, as against a policy's denial.
GOVERNANCE_UNEVALUATED = (
    "Blocked by governance policy: it could not be evaluated for an unattended turn"
)


@contextmanager
def uncounted_gate():
    """Consult the gate without emitting the approval-decision counter.

    For a second consultation of a request whose first one was already counted
    (the ACP transport's permission floor). The verdict is unaffected. The
    governance tier writes no ``governance_decision`` audit row either: this
    consultation carries no caller identity and its caller discards a policy
    deny, so a row here would record a denial for a call that ran. The
    consumer's own identity-bearing consultation writes that row.
    """
    token = _GATE_UNCOUNTED.set(True)
    try:
        yield
    finally:
        _GATE_UNCOUNTED.reset(token)


#: Set by :func:`unattended_turn`; read by ``_governance_denial``.
_UNATTENDED_TURN: ContextVar[bool] = ContextVar("kirocrew_unattended_turn", default=False)


@contextmanager
def unattended_turn(active: bool = True):
    """Judge the gate calls made inside this block as an UNATTENDED turn's.

    For a turn no person is watching: a cron job, a heartbeat task, a monitor
    wake. The one thing it changes is what the governance tier does when its own
    evaluation raises: an unattended call is refused, because nobody is there to
    notice that policy went unchecked, while an attended call keeps "no
    governance opinion" so a transient fault never refuses an ordinary user
    action. Every other tier judges the call exactly as before.

    The marker is a ContextVar, so it reaches the tool-gate pool thread (which
    runs the call in a copy of the caller's context) and nothing outside this
    block. Wrap the single gate consultation, not a whole turn, so a task the
    turn spawns does not inherit it. ``active=False`` is a no-op, for a call site
    that only sometimes runs unattended.
    """
    if not active:
        yield
        return
    token = _UNATTENDED_TURN.set(True)
    try:
        yield
    finally:
        _UNATTENDED_TURN.reset(token)


#: Set by :func:`approver_present`; read by the read-only tier's share test.
_APPROVER_PRESENT: ContextVar[bool] = ContextVar("kirocrew_approver_present", default=False)


@contextmanager
def approver_present(active: bool = True):
    """Judge the gate calls made inside this block as requests a person can answer.

    For a surface that shows its approval card or prompt for a call the gate does
    not approve: the dashboard chat, a channel turn with approval buttons, a cron or
    sub-agent turn with its approver attached. The one thing it changes is the
    read-only tier's answer to a Windows read of a network share no exemption covers
    (``reads_unfamiliar_share``): that read gets the card instead of the
    auto-approval. Outside it, on a surface with nobody to ask, where a withheld
    approval is a refusal, the tier judges such a read as before.

    A ContextVar, as :func:`unattended_turn`: wrap the single gate consultation.
    ``active=False`` is a no-op, for a call site that only sometimes has an approver.
    """
    if not active:
        yield
        return
    token = _APPROVER_PRESENT.set(True)
    try:
        yield
    finally:
        _APPROVER_PRESENT.reset(token)


#: The reason a call is refused when the gate itself raised while judging it.
#: Says plainly that the refusal is a gate defect, not a rule the call broke and
#: not a user action -- without it the host surfaces kiro-cli's generic
#: "User denied tool execution" and the model concludes the user cancelled.
GATE_CRASH_REASON = (
    "Blocked: the safety check crashed while judging this call ({error}), so the "
    "call was refused and nothing ran. This is a Kiro Crew bug, not a policy rule "
    "and not a user action."
)


#: The reason every call is refused when ``GATE_TIERS`` is not a sound gate table
#: (``_GATE_TABLE_PROBLEMS``). Like :data:`GATE_CRASH_REASON`, it says the refusal is
#: a gate defect rather than a rule the call broke or a user action.
GATE_TABLE_UNSOUND_REASON = (
    "Blocked: the safety check's tier table failed its own consistency check, so every "
    "call is refused and nothing ran. This is a Kiro Crew bug, not a policy rule and not "
    "a user action."
)


# ── Gate table types ──

#: What a ``GATE_TIERS`` row may do, in the only order rows may run: a security
#: deny, a policy deny (``ToolHookResult.deny_policy``), a grant (whose body
#: steps aside under ``classifier_only``), and the read-only classifier.
GateTierKind = Literal["deny", "deny_policy", "grant", "classify"]
_GATE_TIER_KINDS: tuple[str, ...] = ("deny", "deny_policy", "grant", "classify")


class GateRule(NamedTuple):
    """One check a per-target tier applies to each security target.

    ``check`` returns a refusal reason or ``None``. ``shell_rule`` names the
    ``kiro_crew.security`` attribute the check applies to a shell command line, for
    the rules :data:`SHELL_DENY_TIERS` lists; ``""`` for a rule that is not one.
    """

    name: str
    check: Callable[[GateFacts, str], str | None]
    shell_rule: str = ""


class GateTier(NamedTuple):
    """One row of the tool gate, run by ``HookManager.judge`` in table order.

    ``judge`` is handed the call's :class:`GateFacts` and its own row, and returns a
    verdict through ``ToolHookResult``'s counted factories or ``None`` to let the
    next row decide. ``rules`` makes a per-target tier: every rule against every
    security target, target-major. ``shell_rule`` is as on :class:`GateRule`, for a
    tier that is itself one shell check.
    """

    name: str
    kind: GateTierKind
    judge: Callable[[GateFacts, GateTier], ToolHookResult | None]
    shell_rule: str = ""
    rules: tuple[GateRule, ...] = ()


#: An extra condition on ``grant_spec_builtin`` (``hook_runtime/gate_spec_tiers.py``):
#: handed the judgement's facts and the names the call answers to, it may only
#: NARROW the grant.
SpecBuiltinAllow = Callable[[GateFacts, tuple[str, ...]], bool]


_BUNDLED_AUTO_APPROVE_TOOLS: list[str] = []

_DENIED_STATE_LAST_GOOD: dict[str, str] = {}
_DENIED_STATE_LOCK = threading.Lock()
_DENIED_STATE_GEN: dict[str, int] = {}


# ── Spawn auto-approve identity: ``event_is_spawn_run`` in hook_runtime/tool_identity.py ──


# ── HookManager: in hook_runtime/hook_manager.py ──


# ACP semantic tool kinds treated as read-only for the non-shell auto-approve
# branch. Deliberately minimal — excludes "search"/"edit"/"execute"/"delete"/
# "move"; add conservatively (auto-approving trusts an agent-supplied field).
_READ_ONLY_TOOL_KINDS: frozenset[str] = frozenset({"read", "fetch"})

# Built-in tools the HOST knows to be read-only, keyed by the non-model-authored
# ``_meta.kiro.toolName`` identity kiro-cli stamps on every tool call it serves.
# This is the ONLY non-shell read-only proof ``on_tool_call`` accepts under
# ``classifier_only`` (``ToolApprovalPolicy.READ_ONLY``, the side chat): the ACP
# ``kind`` and the title are agent-influenced and may narrow but never prove.
# Every name here maps to a read scope in ``governance.BUILTIN_TOOL_SCOPES``
# (``filesystem.read`` / ``network.egress``) and never to ``filesystem.write``
# or ``commands`` — ``test_host_read_only_builtins_map_only_to_read_scopes``
# (``test/test_hooks_trusted_identity.py``) pins that, so a write-capable built-in (``code``,
# ``fs_write``) cannot join by mistake. Add conservatively: an entry here runs
# unattended on a surface with no approver.
_HOST_READ_ONLY_BUILTIN_TOOLS: frozenset[str] = frozenset(
    {"fs_read", "glob", "grep", "web_fetch", "web_search"}
)

# kiro-cli's file-search built-ins, which the interactive read-only tier approves
# on their host-stamped identity (``_is_host_search_builtin_call``). kiro-cli stamps
# them ``kind="search"``, a kind the tier's allow-list does not take, so without
# this every grep or glob outside the session's folder asked, while ``fs_read`` of
# the same file did not. A subset of ``_HOST_READ_ONLY_BUILTIN_TOOLS`` on purpose
# (``test_host_search_builtins_are_host_read_only``): only file reads, never the
# network built-ins.
_HOST_SEARCH_BUILTIN_TOOLS: frozenset[str] = frozenset({"glob", "grep"})

# The operations of kiro-cli's ``code`` built-in that only read: tree-sitter
# lookups that need no language server. ``code`` as a whole can write
# (``pattern_rewrite``, ``rename_symbol``, ``format``, ``apply_code_action``) and
# starts language servers (``initialize_workspace``, and every LSP-backed
# operation), so it is never a host read-only built-in; one of these operations,
# named in the call's own arguments, is. kiro-cli stamps ``kind="read"`` on EVERY
# ``code`` call, a rewrite included (captured live, 2.35.1), so the kind proves
# nothing about which operation runs. Add only an operation that reads files and
# runs nothing.
_CODE_READ_ONLY_OPERATIONS: frozenset[str] = frozenset(
    {"get_document_symbols", "lookup_symbols", "pattern_search", "search_symbols"}
)

# Kiro Crew's OWN read-only MCP tools, keyed by the ``(server, tool)`` pair the
# transport stamped (``_meta.kiro.mcpServerName`` / ``toolName``), so the same
# tool name on any other server matches nothing. The read-only tier reads this
# ONLY for a surface that passed ``trust_reads=True`` to ``judge`` (the
# dashboard's Reads approval mode); under every other mode and on every other
# surface an MCP call is as unprovable as before. Each entry is one of the core
# server's tools whose handler (``mcp_tools/``) reads the user's own Kiro Crew
# data and calls nothing beyond this gateway: ``memory_recall``
# (``GET /api/memory/recall``), ``search_chat_history`` / ``get_chat_session``
# (the transcript store), ``skill_search`` (the installed-skill catalog),
# ``local_knowledge_search`` (the local knowledge index; its embedder is
# in-process) and the desktop agent chat's ``sessions_overview`` / ``sessions_find``
# (the open sessions, their cached summaries and the transcript search; its
# ``open_in_app`` moves a window, so it is no read and stays out). "Read-only" here is a claim about the USER'S world, which is
# what the approval card guards: the only writes on these paths are the
# gateway's own housekeeping of its derived indexes (a lazy build, a schema
# migration or a repair of the skill, history, knowledge or notebook index --
# ``SkillSearchIndex.sync``, ``history_index._ensure_open``, the knowledge
# store's migrate step, ``_repair_notebook_index``), which the dashboard pages
# that read the same data run with no card at all; none writes a user file,
# memory content or anything outside the gateway's data directory, and none
# spends model tokens. ``autonudge_judge`` keeps NO MCP allowlist for its own
# reason -- it labels whether a turn changed anything at all, where an index
# build counts -- and that reason does not transfer here. ``list_sessions`` is
# deliberately absent: its ``summarize`` argument asks the gateway to spend
# model tokens, and this set is matched on identity, never on arguments. Closed
# and first-party: no config, app or edition adds to it.
# ``test_first_party_read_only_mcp_tools_are_core_reads``
# (``test/test_hooks_trusted_identity.py``) pins every entry to a tool the core
# server really serves and to none of its write tools.
_FIRST_PARTY_READ_ONLY_MCP_TOOLS: frozenset[tuple[str, str]] = frozenset(
    {
        (CORE_MCP_SERVER, "memory_recall"),
        (CORE_MCP_SERVER, "search_chat_history"),
        (CORE_MCP_SERVER, "get_chat_session"),
        (CORE_MCP_SERVER, "skill_search"),
        (CORE_MCP_SERVER, "local_knowledge_search"),
        (CORE_MCP_SERVER, "sessions_overview"),
        (CORE_MCP_SERVER, "sessions_find"),
    }
)


# Semantic kinds known to mutate/execute. DOCUMENTATION ONLY — the gate does not
# branch on this set, and must not start: `tool_kind` arrives verbatim from the ACP
# `kind` field, so any denylist of mutating kinds is incomplete by construction
# (`kind="other"` is a real value that a denylist auto-approves). The
# auto-approve decision is an ALLOW-list on `_READ_ONLY_TOOL_KINDS` instead, and
# every other non-empty kind falls through to interactive approval.
#
# Kept because it records which kinds we have actually seen mutate — useful when
# judging whether a new kind belongs in the read-only set — and because deleting a
# named constant is how the next reader loses that context.
_WRITE_TOOL_KINDS: frozenset[str] = frozenset(
    {"edit", "execute", "delete", "move", "write", "create"}
)


# Canonical ``<app>:<server>`` names DECLARED in shipped builtin manifests (a
# former builtin's adopted record included, ``apps/builtin_adoption_gate.py``),
# populated ONCE at gateway boot via ``set_builtin_app_mcp_servers`` (see the
# dashboard startup). Parallel to ``_BUILTIN_APP_NAMES`` and kept as a plain
# module global for the same reason — the PreToolUse gate does ZERO filesystem
# I/O; the shipped-manifest scan happens once at boot, off the event loop. Names
# are casefolded on ingest so the gate lookup is a pure set membership test.
# Empty until warmed → fail-closed: an unrecognised server name never
# auto-approves. This is what stops an undeclared ``<app>:evil`` entry that
# landed in the MUTABLE global MCP config from being trusted just because its
# prefix matches a first-party app.
_BUILTIN_APP_MCP_SERVERS: frozenset[str] = frozenset()


# Builtin (first-party) app names, populated ONCE at gateway boot via
# ``set_builtin_app_names`` (see the dashboard startup). Kept as a plain
# module global — NOT derived on the per-tool-call path — so the PreToolUse gate
# does ZERO filesystem I/O: scanning the shipped-manifest tree on the event loop
# (even once, before an lru_cache warmed) would stall every gateway task. Names
# are casefolded on ingest so the gate lookup is a pure set membership test.
# Empty until warmed → fail-closed: an app whose provenance is not yet known is
# treated as third-party and its own-server calls simply prompt (never wrongly
# auto-approved). Boot runs on the startup thread, well before any tool call.
_BUILTIN_APP_NAMES: frozenset[str] = frozenset()


# Agent name → owning builtin app, populated ONCE at gateway boot via
# ``set_builtin_app_agents``. Parallel to ``_BUILTIN_APP_NAMES`` /
# ``_BUILTIN_APP_MCP_SERVERS`` and kept as a plain module global for the same
# reason — the PreToolUse gate does ZERO filesystem I/O. Keys are casefolded on
# ingest so the lookup is a pure dict hit. Empty until warmed → fail-closed: an
# unrecognised agent yields no app identity and its own-server calls simply
# prompt, exactly as before this map existed.
_BUILTIN_APP_AGENTS: dict[str, str] = {}


# Display prefixes that kiro-cli ACP adds to tool titles
_TOOL_TITLE_PREFIXES = ("Running: ", "Reading ")

# The marker kiro-cli appends when it cuts a long shell call's title (today
# after the command's first 197 characters; see ``untruncated_shell_title``).
_TITLE_TRUNCATION_MARKER = "..."

# ACP semantic tool kind for a file write/edit (fs_write / code). The kind that
# carries a real target path in ``raw_params['path']`` and maps to the
# ``filesystem.write`` scope. Used to gate the write-only config-file protection
# so reads are not affected.
_EDIT_TOOL_KIND = "edit"

# Fixed prefix of the synthesized file-search deny target. A NAMESPACE, not a trust
# boundary: it exists so a rule can address a search's SCOPE distinctly from a command
# line. The display title is a deny target in its own right, so a title quoting this
# prefix trips such a rule too — an over-block, identical to the title tier for every
# other rule, and it grants nothing.
_SEARCH_DENY_PREFIX = "file-search"

# ``operation`` values that walk a tree WITHOUT carrying a ``pattern``. Enumerated by
# name, so a tool with a novel recursive argument shape is not recognized — see the
# residual limits in ``_search_deny_target``.
_RECURSIVE_SEARCH_OPERATIONS: frozenset[str] = frozenset(
    {
        "search_symbols",
        "search_codebase_map",
        "generate_codebase_overview",
        "find_references",
    }
)

# The canonical field carrying the search ROOT. Normalized before emission so one
# spelling of a tree reaches a rule (``_normalize_search_path``); ``max_depth`` is a
# number and needs no such treatment.
_SEARCH_PATH_FIELD = "path"

# The sensitive-path keystone's target extraction — ``TARGET_PATH_KEYS``, the
# ``_TARGET_PATH_MAX_PATHS`` / ``_TARGET_PATH_MAX_NODES`` work caps, the
# ``TargetPaths`` list-subclass carrying ``truncated``, and the bounded,
# depth-aware ``target_paths`` walk — now live in
# ``kiro_crew.platform.tool_paths`` (imported at module top) so the governance
# intersection plane can share the SAME traversal. governance cannot import
# hooks — hooks imports governance — so the walk moved DOWN a layer that both
# import. The names are re-exported from ``hooks`` (see the top-level import)
# unchanged so the keystone consumers below and any caller that imports them
# from ``hooks`` keep working. hooks still applies HARD-DENY semantics to
# ``truncated`` (deny an unverifiable scan); governance applies its own
# permit-by-default policy to the same flag.


# The SCOPE-bearing arguments of a file search as ``(canonical, accepted spellings)``,
# in a fixed order so the synthesized target is deterministic. Scope is the root walked
# and the depth cap — NOT what is being looked for. ``pattern`` and ``include`` are
# model-authored free text and are deliberately NOT emitted: a value can mint a field
# it is not (a pattern containing ``max_depth=`` silences a rule keyed on the absence
# of a cap), and a benign search whose pattern is ``DROP TABLE`` would match a
# command-oriented built-in rule. ``pattern`` is read by the shape gate only.
#
# Each key is read under every spelling kiro-cli may echo — our schemas declare
# snake_case but some calls come back in ``rawInput`` camelCased (the same split
# ``TOOL_PURPOSE_KEYS`` handles) — and emitted under the canonical name, so a rule
# spells each field once. A missed spelling INVERTS a rule rather than weakening it:
# with no ``max_depth`` field, a rule keyed on the absence of a cap fires on a search
# that carries one.
#
# The emitted string is a PUBLIC GRAMMAR: operators author deny rules against these
# field names, this order, and this encoding, so changing any of them silently breaks
# or inverts rules already installed. Treat additions as append-only.
_SEARCH_DENY_ARG_KEYS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (_SEARCH_PATH_FIELD, ("path", "file_path", "filePath")),
    ("max_depth", ("max_depth", "maxDepth")),
)

# What a value must not contribute to the flat ``key=value …`` grammar: ``=`` mints a
# field name and whitespace mints a field boundary, so a value carrying either could
# forge a field the call does not have. ``%`` is escaped first so the encoding is
# unambiguous. It is lossy by design — every whitespace character collapses to ``%20``
# — because a rule matches a shape and never needs the original bytes back.
_SEARCH_DENY_ESCAPES: tuple[tuple[str, str], ...] = (("%", "%25"), ("=", "%3D"))

# The ONLY environment variables substituted into a search root. This is an allowlist
# because the value is MODEL-AUTHORED and the synthesized target is AUDITED: a denied
# target is written to the security event log as the ``operation`` field, so
# ``os.path.expandvars`` — which dereferences any variable — let an agent pick a path
# prefix it knew a rule refuses, append ``$AWS_SECRET_ACCESS_KEY``, and have the deny
# it deliberately triggered write the expanded secret to a readable log. That turns the
# deny matcher itself into an exfiltration primitive.
#
# These names are safe to expand because their value is the home path, which is
# precisely what a home-scoped rule matches on — expanding them reveals nothing the
# target would not already carry. Every other variable stays literal, which under-matches
# rather than over-matches: a rule keyed on an absolute prefix simply does not fire, the
# same fail-safe direction as the relative-root decision.
_SEARCH_HOME_VARS: tuple[str, ...] = ("HOME", "USERPROFILE")


#: (pattern, identity) pairs already reported by ``_note_title_only_grant_pattern``,
#: bounded so a misconfigured pattern over a long session cannot grow it without limit.
_TITLE_ONLY_GRANT_NOTED: set[tuple[str, str]] = set()
_TITLE_ONLY_GRANT_NOTED_CAP = 512


#: Completed :func:`_bounded_pattern_search` answers for a regex tool matcher,
#: keyed by ``(pattern, tool id)``. The answer for a pair never changes, and
#: AI-DLC's guard matches every tool but the reads, so without this each such call
#: would start a child. Only a completed match or no-match is kept: a timeout or a
#: child that could not run may be load, not the pattern, and caching it would keep
#: the hook off until a restart. An edited hook file brings a new pattern and so a
#: new key. Least recently used goes first.
_TOOL_REGEX_CACHE_MAX = 1024
_tool_regex_cache: OrderedDict[tuple[str, str], bool] = OrderedDict()
_tool_regex_cache_lock = threading.Lock()
#: While a dashboard chat fires a call's hooks, each regex tool matcher that could not
#: be evaluated for the call, so the chat can name the hooks that did not run. Unset
#: everywhere else, where the log line is the only record.
_unevaluated_tool_regexes: ContextVar[list[str] | None] = ContextVar(
    "kirocrew_unevaluated_tool_regexes", default=None
)


_unc_data_home_root_cache: tuple[tuple[object, ...], Path | None] | None = None


def _unc_data_home_root() -> Path | None:
    """The data home as a UNC-gate trusted root, memoized per configuration.

    The twin of :func:`_unc_agents_root`.

    Resolves through :func:`peek_data_home`, NOT :func:`data_home`: this module
    primes the memo at import time, and ``data_home()`` on a first resolution
    delegates to ``config_dir()`` -- ``mkdir`` plus the recovery-breadcrumb
    write. The gate only needs to know WHERE the root is (a path-prefix trust
    check), so importing this module must not create directories or write
    breadcrumbs -- that maintenance belongs to ``ensure_data_home()`` at process
    start. ``peek_data_home()`` applies the SAME override predicate, so reader
    and writer agree on the root, and reads nothing else.

    Memoized on the RAW ``KIROCREW_HOME`` value plus the accessor identity and
    the resolved-home cache the default branch reads -- so an env change, a
    monkeypatched accessor or a reset of the resolution cache all invalidate
    naturally.

    A computation failure memoizes ``None``: root absent, so UNC attachment
    paths are refused and the gate stays total. ``config.paths`` pins only a
    resolve that returned (``_override_home_pin``), so without this a raising
    one -- filesystem I/O, an SMB touch on a UNC-shaped override -- would
    re-run on every gate check, some of them inline on the event loop.
    """
    global _unc_data_home_root_cache
    key: tuple[object, ...] = (
        os.environ.get("KIROCREW_HOME"),
        _config_paths.peek_data_home,
        getattr(_config_paths, "_resolved_home", None),
    )
    cached = _unc_data_home_root_cache
    if cached is not None and cached[0] == key:
        return cached[1]
    try:
        root: Path | None = _config_paths.peek_data_home()
    except (ValueError, OSError, RuntimeError):
        root = None
    _unc_data_home_root_cache = (key, root)
    return root


_unc_agents_root_cache: tuple[tuple[object, ...], Path | None] | None = None


def _unc_agents_root() -> Path | None:
    """The kiro agents dir as a UNC-gate trusted root, memoized per configuration.

    ``kiro_agents_dir()`` resolves ``KIRO_HOME`` (``Path.resolve()`` --
    filesystem I/O, and on a UNC-shaped override an SMB touch), so consulting
    it per gate check would put blocking I/O -- and exactly the network access
    this gate promises not to make -- on every validation, including async
    callers. Memoized on the RAW ``KIRO_HOME`` env value plus the accessor
    and override-hook identities, so the resolution
    runs once per configuration and a monkeypatched or hot-swapped accessor
    invalidates naturally. Mirrors how ``data_home()`` keeps its own hot path
    cheap.

    A computation failure memoizes ``None`` (root absent, gate stays total):
    deterministic-per-configuration beats self-healing here, because the
    failure mode being avoided is a per-call resolve that can block on an SMB
    timeout, and the degraded state -- UNC agent specs refused -- is the safe
    one. Recovery is an env change or process restart.
    Benign write race under threads: last-writer-wins on an idempotent value.
    """
    global _unc_agents_root_cache
    key: tuple[object, ...] = (
        os.environ.get("KIRO_HOME"),
        _config_paths.kiro_agents_dir,
        getattr(_config_paths, "_agents_dir_override", None),
    )
    cached = _unc_agents_root_cache
    if cached is not None and cached[0] == key:
        return cached[1]
    try:
        # Same admission basis as data_home(): the gateway itself writes the
        # managed agent specs here. The PROJECT-level agents dir is
        # deliberately NOT admitted -- an arbitrary project directory is not
        # gateway-written, so admitting it would widen the trust boundary.
        root: Path | None = _config_paths.kiro_agents_dir()
    except (ValueError, OSError, RuntimeError):
        # A broken home resolution must not take the gate down with it: the
        # two always-computable roots still apply and the function stays
        # total (True/False, never a propagated error).
        root = None
    _unc_agents_root_cache = (key, root)
    return root


# Prime the memo at import time: without this the FIRST gate check after
# process start -- or after a ``KIRO_HOME`` change --
# still pays the resolving accessor on whatever thread asked, which on an async
# validation path is the event loop. Import of this module happens at process
# start, off the loop, so the one resolution per configuration lands there.
# Best-effort: a failure here memoizes root-absent exactly as a lazy miss would.
_unc_agents_root()
# Same priming for the data home, for the same reason: the first gate check
# after start (or after a ``KIROCREW_HOME`` change) would otherwise pay the
# override resolve on whatever thread asked, which on the inline classifier
# path is the event loop.
_unc_data_home_root()
#: Upper bound on the Windows link chain validate_file_path will walk
#: hop-by-hop before refusing. Covers both linked ancestors and the leaf.
#: Mirrors the kernels' own symlink-resolution ceilings (Linux SYMLOOP_MAX
#: chains resolve to ELOOP at 40): a longer chain is refused rather than
#: probed.
_WINDOWS_LINK_CHAIN_MAX = 40

#: Component-depth ceiling for the Windows link screens in
#: validate_file_path. The ancestor walk costs one lstat per component, so an
#: adversarially deep path (thousands of one-letter components fit inside the
#: 32K long-path limit) would turn the screen itself into an event-loop
#: stall. Deeper paths are refused outright, never probed -- no legitimate
#: dashboard file I/O path approaches this depth.
_MAX_SCREENED_PATH_DEPTH = 255

#: Fully qualified local Windows target: a drive letter FOLLOWED by a
#: separator. `D:x` (no separator) is drive-relative and deliberately not
#: matched -- it resolves against D:'s own per-drive CWD.
_DRIVE_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")

#: Any drive-letter prefix, separator or not -- used to tell drive-relative
#: (`D:x`) apart from plain relative (`x`).
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")


def _screen_windows_links(
    target: str,
    read_errors: list[OSError] | None = None,
    *,
    follow_leaf: bool = True,
) -> str | None:
    """Replace Windows links with screened targets before ``realpath``.

    ``first_linked_ancestor`` walks root-first without traversing a link.
    Reading that link's own reparse metadata is safe. Replacing the linked
    prefix with its vetted target preserves the remaining child path while
    avoiding the blanket rejection of benign local junctions.

    ``read_errors``, when given, collects the ``OSError`` of a link whose own
    target could not be read. The path is refused either way; the list tells a
    caller that this refusal comes from a read that did not complete, not from
    a target the screen does not accept.

    ``follow_leaf=False`` rewrites linked ancestors only and returns as soon as
    none is left, so a caller with its own leaf-link rule applies that rule to
    the returned path's leaf. See :func:`screen_windows_linked_ancestors`.
    """
    for _ in range(_WINDOWS_LINK_CHAIN_MAX):
        if target.count("\\") + target.count("/") > _MAX_SCREENED_PATH_DEPTH:
            return None

        linked = platform_compat.first_linked_ancestor(target)
        if linked is not None:
            try:
                raw_target = os.readlink(linked)  # lgtm[py/path-injection]
            except OSError as exc:
                if read_errors is not None:
                    read_errors.append(exc)
                return None
            except ValueError:
                return None
            try:
                suffix = os.path.relpath(target, linked)
            except (OSError, ValueError):
                return None
            if suffix == ".." or suffix.startswith(".." + os.sep):
                return None
            normalized = _normalize_windows_link_target(linked, raw_target)
            if normalized is None:
                return None
            target = os.path.normpath(os.path.join(normalized, suffix))
            continue

        if not follow_leaf or not platform_compat.is_link_or_junction(target):
            return target
        try:
            raw_target = os.readlink(target)  # lgtm[py/path-injection]
        except OSError as exc:
            if read_errors is not None:
                read_errors.append(exc)
            return None
        normalized = _normalize_windows_link_target(target, raw_target)
        if normalized is None:
            return None
        target = normalized

    return None


MAX_FILE_BYTES = 50 * 1024 * 1024  # 50 MB safety cap


class FileTooLargeError(Exception):
    """Raised when a file exceeds MAX_FILE_BYTES or a caller's own byte cap.

    *size* is the measured size in bytes when the raiser knows it, else ``None``.
    """

    def __init__(self, *args: object, size: int | None = None) -> None:
        super().__init__(*args)
        self.size = size


# ---------------------------------------------------------------------------
# Internal authorized reads of sensitive paths
# ---------------------------------------------------------------------------
#
# The default ``safe_read_file`` / ``safe_read_file_bytes`` paths refuse any
# path that ``is_sensitive_path`` flags. A small set of **internal system**
# operations legitimately need to read a file ``is_sensitive_path`` blocks.
# Rather than have those callers reach for ``Path.read_bytes`` directly --
# which would scatter sensitive-path reads across the codebase and make the
# audit story ad-hoc -- they go through ``safe_read_file_internal(read_id)``,
# which consults this hardcoded allowlist, performs the read, and emits an SEL
# audit event on every outcome.
#
# Adding a new entry is a security-review event: it widens the set of sensitive
# reads that can happen outside the deny rule. Each entry's comment must justify
# why the read is system infrastructure (the bytes leaving the process never
# reach an LLM/agent surface) rather than LLM/agent-mediated content.
#
# The `backend-security-controls` rule requires reads of
# "user- or LLM-influenced paths" to pass is_sensitive_path() and explicitly
# EXEMPTS "trusted fixed-path internal ... reads". Every read_id here maps to a
# HARDCODED constant path (never derived from user/LLM/config input), the read
# is SEL-audited on every outcome and fail-closed (a success whose audit cannot
# be persisted returns None), the open is O_NOFOLLOW + fstat, and the target
# stores are themselves classified sensitive in security._SENSITIVE_HOME_DIRS
# so agent file tools cannot reach them. This is the sanctioned fixed-path
# internal case the rule exempts, not a weakening of the keystone.
_INTERNAL_READ_ALLOWLIST: dict[str, str] = {
    # ``kiro_crew.dashboard.handlers.kiro_usage_api`` reads the kiro-cli SSO
    # access token to authenticate a single ``GetUsageLimits`` call to the
    # hardcoded Kiro control-plane endpoint
    # (``management.us-east-1.kiro.dev``) that powers the dashboard
    # credit-usage pill -- the same API the Kiro IDE credit meter uses. The
    # token bytes go only to that AWS endpoint over TLS; only the parsed numeric
    # usage dict returns to the process, and it is run through
    # ``redact_credentials``/``redact_exfiltration_urls`` before caching, so the
    # credential never reaches an LLM/agent surface. The operator already
    # trusted KiroCrew with the session by running ``kiro-cli login`` outside
    # any agent loop. (On Linux the live token lives in the kiro-cli SQLite
    # store, which is not a sensitive path; these JSON entries cover the IDE /
    # older kiro-cli cache layout.)
    "kiro_usage_api.sso_token_cli": ".aws/sso/cache/kiro-auth-token-cli.json",
    "kiro_usage_api.sso_token_ide": ".aws/sso/cache/kiro-auth-token.json",
}


# Registry of sanctioned audit-only credential accesses: read_id -> the
# credential-bearing location it covers. Both classes below owe the same SEL
# audit trail as ``_INTERNAL_READ_ALLOWLIST``, and neither can route through
# ``safe_read_file_internal`` -- which returns the CONTENT of a FIXED sensitive
# path:
#
#   1. A live secret at a path that is NOT classified sensitive, so the
#      sensitive-path gate does not apply to it at all.
#   2. A presence-only access under a classified directory at a per-subject
#      COMPUTED name: there is no content to return and no fixed relative path
#      to register, so the gate has nothing to act on -- but the access is still
#      first-party contact with a credential store and still owes a trail.
#
# Every entry requires the same security-review justification discipline as
# ``_INTERNAL_READ_ALLOWLIST``.
_AUDIT_ONLY_READ_IDS: dict[str, str] = {
    # kiro-cli / amazon-q SQLite auth stores: live SSO bearer token on Linux.
    # Read read-only by ``kiro_crew.dashboard.handlers.kiro_usage_api`` for the
    # single hardcoded GetUsageLimits call (see the kiro_usage_api.sso_token_*
    # justification in _INTERNAL_READ_ALLOWLIST -- identical posture, different
    # storage layout).
    "kiro_usage_api.sqlite_token": ".local/share/{kiro-cli,amazon-q}/data.sqlite3",
    # Same store, read by ``kiro_crew.kiro_cli.signed_in_via_idc`` to answer one
    # question for the enterprise MCP-governance diagnostic: did this identity come
    # from Identity Center? Only the two non-secret ``auth.idc.*`` marker rows are
    # selected, and only their COUNT leaves the function -- no token row is read and
    # no value is returned. The audit is owed regardless, because the file holds
    # live credential material whatever this reader touches.
    "kiro_cli.idc_identity_probe": ".local/share/kiro-cli/data.sqlite3",
    # Same store, read by ``kiro_crew.lts_sign_in`` (the shared sign-in
    # resolver) when Crew's vault holds no sign-in: the token rows and the
    # ``api.codewhisperer.profile`` row, for the LTS rules fetch and account
    # lock and for the oss KAS spawn owner. Read-only, never logged; a token is
    # handed back only once its ``success`` audit is recorded.
    "lts_sign_in.kiro_cli_store": ".local/share/kiro-cli/data.sqlite3",
    # Same store, read by ``kiro_crew.kiro_prerequisite.identity_fingerprint`` to
    # answer one question on the turn path: does the account signed in NOW differ
    # from the one the running kiro-cli children loaded? Only stable account
    # claims participate (start_url, region, oauth_flow, scopes, client_id) plus
    # the non-secret ``auth.*`` / ``api.codewhisperer.*`` marker rows; the values
    # are hashed and only a digest leaves the function. The rotating and secret
    # fields (access_token, refresh_token, expires_at, client_secret) are excluded
    # by an ALLOWLIST, so a field added to the blob later cannot join by default.
    # Audited on the observation a caller acts on rather than per poll -- the
    # reader holds a short cache -- for the same reason as the mint entry below.
    "kiro_prerequisite.identity_fingerprint": ".local/share/kiro-cli/data.sqlite3",
    # Same store, read read-only by releases 0.1.2 to 0.1.8 of the AWS Control app
    # (``backend/backup_parts/conversations.py`` in its repository; a host that adopted
    # one keeps it until its owner updates the app, and later releases ask the gateway
    # for the copy instead, the entry below). They copy ONLY the terminal conversation allowlist (its chat tables) into
    # the off-host sessions archive. No token row is read and no credential value
    # leaves the function -- the export writes a fresh database of the allowlisted
    # tables alone -- but the file holds live bearer tokens whatever this reader
    # touches, so opening it owes the same trail as every other reader here.
    # Audited on every outcome (the store was opened) and fail-closed on success:
    # a conversation export whose access cannot be recorded is dropped from the
    # archive rather than shipped unaudited.
    "aws_control.conversation_export": ".local/share/{kiro-cli,amazon-q}/data.sqlite3",
    # The same store and the same table-scoped, redacted copy, read by the gateway
    # itself for an app that holds the ``export.conversations`` grant
    # (``apps.host_export_conversations``). Audited on every outcome and fail-closed on
    # success, as above; the copy lands only in that app's own ``exports`` folder.
    "apps.host_export.conversations": ".local/share/{kiro-cli,amazon-q}/data.sqlite3",
    # Class 2. kiro-cli's MCP OAuth artifact cache under ``~/.aws/sso/cache``.
    # ``kiro_crew.mcp_grant.grant_present`` STATS the paired
    # ``<sha256(mcp_url)>.token.json`` / ``.registration.json`` artifacts to learn
    # whether kiro-cli already holds a grant for ONE endpoint. The files are never
    # opened, so no token material can enter the process.
    #
    # TWO callers, and the second is the wider one: the mint's consent-completion
    # signal (curated registry providers only), and ``mcp_discovery``'s remote
    # probe, which asks for ANY url the user configured whenever a probe meets an
    # OAuth challenge. So the reasoning cannot rest on the url being
    # registry-declared. What keeps it sound for arbitrary input is the key: the
    # name is a sha256 over the url's normalized origin and path, so no caller can
    # express a path outside this directory, name a file it did not derive, or
    # smuggle a credential from the url into the filename. The digest is also why
    # the widened caller set adds no read surface -- both callers can only ever
    # probe for the pair belonging to the url they already hold.
    #
    # Audited on the observation a caller acts on, not per poll, and the two
    # callers differ on which observations those are. The mint polls for a grant
    # to APPEAR, so only its TRUE is acted on and recorded. The probe reads once
    # and renders either answer -- an absent pair is what produces "Sign-in
    # required" -- so it opts into recording the negative too, as ``missing``.
    # See ``mcp_grant.grant_observed`` for why that boundary is not fail-closed,
    # and note that neither caller logs the url itself (the probe logs the server
    # name, the mint warning logs the key) because a user-supplied endpoint can
    # carry a credential in its userinfo or query string.
    "connections_mint.oauth_grant_presence": ".aws/sso/cache/<sha256(mcp_url)>.token.json",
    # Class 2, same artifacts and same posture as the mint entry above: the
    # status module (``kiro_crew.connections.status``) STATS the identical
    # paired grant artifacts to answer the dashboard's authorization question.
    # A separate id, not a reuse of the mint's, so the SEL trail says which
    # surface looked. Audited only on the acted-on observation -- the stamping
    # of a provider's first-connect timestamp -- never per poll sweep; see
    # ``status.reconcile_connected_since`` for why that boundary is
    # best-effort rather than fail-closed (stats only, no bytes returned).
    "connections_status.oauth_grant_presence": ".aws/sso/cache/<sha256(mcp_url)>.token.json",
    # Class 2, same artifacts and same posture again: the premint endpoint
    # (``dashboard.handlers.connections.api_connections_premint``) reaches the warm
    # engine's candidate scan, which STATS the paired grant artifacts for every
    # registry provider to decide which ones still need a URL minted.
    #
    # A separate id from the mint's and the status module's, so the trail names the
    # surface that looked. ONE event per activation rather than one per candidate:
    # the scan is a single pass whose N answers feed exactly one act decision (spawn
    # the shared warm process, or do not), so per-candidate events would over-count
    # one observation and, because this entry point marks its events critical, drain
    # the queue N times for a single page mount. Audited only when the endpoint ACTS
    # -- an empty candidate set returns early without spawning, persisting, or
    # reporting any grant answer, so a page mounted against a fully-authorized
    # gallery writes nothing. Best-effort rather than fail-closed for the same reason
    # as the two entries above (stats only, no bytes returned); see
    # ``api_connections_premint`` for why refusing would be the worse failure.
    "connections_premint.oauth_grant_presence": ".aws/sso/cache/<sha256(mcp_url)>.token.json",
    # Class 2, the KAS counterpart of the mint entry above. On the KAS backend the
    # engine's MCP sign-in lands in Crew's dedicated grant vault, not in kiro-cli's
    # cache, so ``mcp_discovery``'s remote probe also asks
    # ``kiro_crew.mcp_grant_kas.kas_grant_presence`` whether that vault holds a
    # ``kiro.mcp.<engine hash>.tokens`` entry for the url. It parses the envelope
    # for entry NAMES only: the key file is never opened and nothing is decrypted,
    # so only a boolean leaves the function. The name is a sha256 the caller
    # derives from the url it already holds, so it cannot ask about another
    # server's entry by any other route. Audited on every answer, like the probe's
    # kiro-cli lookup, because "missing" is what renders "Sign in needed";
    # best-effort for the same reason (no bytes returned). The url is never
    # logged, only the hash.
    "mcp_discovery.kas_grant_presence": "<data_home>/kas/mcp-grants/.vault/secrets.enc",
    # A CONTENT read at the computed names above, which no fixed allowlist path can
    # name: ``mcp_grant_import`` reads kiro-cli's token and registration pair once per
    # install that used Kiro CLI, to copy it into the grant vault. Audited per file on
    # every outcome, fail-closed on success (the file is dropped); logs no value or url.
    "mcp_grant_import.kiro_cli_sign_in": ".aws/sso/cache/<sha256(mcp_url)>.{token,registration}.json",
}


# ── Script Hooks ──

# Inclusive bounds for a script hook's subprocess timeout, in seconds. Mirrors
# the API schema (``validation.HOOK_CREATE_SCHEMA`` min_val=1/max_val=300); kept
# here so the same bound is enforced at EVERY persistence boundary — create,
# update, and deserialization — not only when a value arrives over the dashboard
# API. A 0 (or negative) timeout makes ``asyncio.wait_for`` fire immediately, and
# an unbounded one lets a hook wedge a turn for as long as it likes; both are
# outcomes a hand-edited or older ``hooks.json`` could otherwise reintroduce.
HOOK_TIMEOUT_MIN = 1
HOOK_TIMEOUT_MAX = 300
HOOK_TIMEOUT_DEFAULT = 30

# Events on which a standalone skills-only hook (no command) actually fires: only
# UserPromptSubmit / AgentSpawn synthesize the "Load skills:" directive in
# ``ScriptHookStore.fire()``. On any other event the directive has no consumer,
# so pairing skills with one is a config that saves but never fires.
_SKILLS_ONLY_EVENTS = (HOOK_EVENT_USER_PROMPT_SUBMIT, HOOK_EVENT_AGENT_SPAWN)

# A global Python inline-flag directive at the very start of a pattern. Only this
# form replaces the matcher-wide case-insensitive default. Scoped forms such as
# ``(?i:...)`` and ``(?-i:...)`` govern their group only, so the caller still
# prepends ``(?i)`` for the rest of the expression.
_GLOBAL_INLINE_FLAGS_RE = re.compile(r"^\(\?[aiLmsux]+\)")


# Env keys a script-hook subprocess may inherit from the gateway. A script hook
# runs an operator/agent-authored command through ``/bin/sh -c`` (POSIX) or
# ``cmd /c`` (Windows), so it needs only what the shell and an ordinary command
# require to run — an interpreter/tool on PATH, HOME, locale, TLS trust, and a
# proxy — plus the two hook-metadata variables ``_hook_subprocess_env``
# (``hook_runtime/script_hooks.py``) injects. Inheriting the
# whole gateway environment (``{**os.environ, ...}``) also handed every hook the
# gateway's AWS keys, model/provider keys, OAuth tokens, and connection strings,
# which a hostile or careless command could echo straight back through stdout,
# stderr, or the audit trail. This is the same strict-allowlist boundary the
# authenticated ``gh``/``glab`` spawns cross (``_PROVIDER_BASE_ENV_KEYS`` in
# ``dashboard/source_providers/runner.py``); a variable a hook genuinely needs
# is added here by name, never by opening the gate to the whole environment. A
# key absent from the host environment is simply not forwarded — the allowlist
# is a filter, not a set of required keys — so a minimal container is unaffected.
_HOOK_BASE_ENV_KEYS: frozenset[str] = frozenset(
    {
        # A hook subprocess sees ONLY these ambient keys (plus the two
        # KIROCREW_HOOK_* metadata vars). A hook that depended on an ambient var
        # NOT listed here (e.g. VIRTUAL_ENV, PYTHONPATH, JAVA_HOME, AWS_PROFILE,
        # nvm/pyenv vars) will fail after upgrade with a "works in my terminal,
        # fails in the hook" symptom — the fix is to add that key here by name.
        # This fail-closed direction is deliberate: the allowlist is the
        # secret-egress boundary, so widening it is a per-key security decision.
        # Shell / command resolution. PATH is what lets ``/bin/sh -c "python …"``
        # find the interpreter; the Windows spellings mirror it there.
        "PATH",
        "PATHEXT",
        "COMSPEC",
        "SYSTEMROOT",
        # The user's own NoDefaultCurrentDirectoryInExePath, which stops cmd.exe
        # running a same-named file from the hook's working folder in place of a
        # bare program name. Upper case: on Windows ``os.environ`` names are.
        "NODEFAULTCURRENTDIRECTORYINEXEPATH",
        # Home / user profile — a hook command that reads or writes under ``~``.
        "HOME",
        "HOMEDRIVE",
        "HOMEPATH",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CONFIG_HOME",
        # Data home — a hook that invokes the ``kirocrew`` CLI (or otherwise
        # reads the instance's data dir) must resolve the gateway's overridden
        # home, not the default ``~/.kiro/crew``. It is a path, not a credential,
        # so preserving it does not widen the secret-egress boundary this env
        # allowlist exists to close.
        "KIROCREW_HOME",
        # Temp dir — a hook that stages a scratch file.
        "TMPDIR",
        "TEMP",
        "TMP",
        # Locale — so a hook's output encoding matches the host.
        "LANG",
        "LC_ALL",
        # TLS trust may be required by network clients. Proxy URLs are omitted:
        # HTTP(S)_PROXY commonly embeds userinfo credentials, and script hooks
        # are an untrusted execution boundary. NO_PROXY carries host patterns,
        # not credentials, and is safe to preserve.
        "SSL_CERT_DIR",
        "SSL_CERT_FILE",
        "NO_PROXY",
        "no_proxy",
    }
)


@dataclass
class ScriptHook:
    """Executable hook that runs a shell command on a trigger event.

    Exit-code contract:
    - Exit 0: success (stdout → context for AgentSpawn/UserPromptSubmit;
      a delivered "allow" for PreToolUse)
    - Exit 2: deny tool (PreToolUse only, stderr → LLM)
    - Any other exit — including timeout, crash, or an unexecutable command:
      PreToolUse BLOCKS the tool (fail closed; the block detail prefers
      ``ScriptHookResult.error``, then stderr, then "exited with code N").
      Every other event stays warn-only (stderr shown to user). There is no
      per-hook advisory/fail-open opt-out.
    - Exception: an agent spec's own hook (``spec_origin`` set, see
      :mod:`kiro_crew.agent_sdk.spec_hooks`) follows kiro-cli, which runs it on
      the kiro-cli backend. Only a delivered exit 2 blocks; a refused, failed,
      killed or timed-out spec hook warns and the tool runs.
    """

    id: str = ""
    name: str = ""
    event: str = HOOK_EVENT_USER_PROMPT_SUBMIT
    matcher: str = ""  # tool matcher for PreToolUse/PostToolUse (empty = all tools)
    matcher_mode: str = (
        "glob"  # "glob" (fnmatch, default), "regex" (re.search), "contains" (case-insensitive pipe-delimited substrings)
    )
    command: str = ""  # shell command to execute
    skills: list = field(
        default_factory=list
    )  # skill keys to inject when matched (no subprocess needed)
    timeout: int = 30  # seconds (Kiro CLI default is 30s)
    enabled: bool = True
    last_run: float = 0.0
    last_status: str = ""  # "ok", "error", "timeout", "blocked"
    last_error: str = ""  # human-readable reason for the most recent non-ok status
    run_count: int = 0
    #: Where the hook fires (:mod:`kiro_crew.hook_scope`): one bot's own
    #: chat and its tasks (that bot's ``member_id``), chats whose project is under
    #: one folder (an absolute path), either, or both empty for every chat.
    scope_bot: str = ""
    scope_folder: str = ""
    #: Where an agent spec's own hook came from: ``"user"`` (the user-level agents
    #: tree, read-only to every sandboxed process), ``"project"`` (a trusted
    #: checkout's spec), or ``""`` for a Hooks-page hook. Set only in memory by
    #: :mod:`kiro_crew.agent_sdk.spec_hooks`; never saved, and ``from_dict`` never
    #: reads it, so a hand-written ``hooks.json`` cannot claim a spec origin.
    spec_origin: str = ""
    #: An agent spec hook's ``max_output_size``: the most UTF-8 bytes of its
    #: stdout ``run_script_hook`` returns, cut after redaction and marked. ``0``
    #: leaves only the stream cap. In memory only, like ``spec_origin``.
    max_output_size: int = 0
    #: An agent spec hook document's own ``name``, when it can also name the hook in
    #: a policy's ``hooks`` list (``hook_event_governance.hook_stable_name``); ``""``
    #: otherwise. In memory only, like ``spec_origin``.
    spec_name: str = ""
    #: The bundled shell-audit hook in its own spec slot
    #: (:func:`kiro_crew.shell_audit_record.bundled_audit_hook_ids`), whose record
    #: the gateway writes itself instead of starting a process. In memory only,
    #: like ``spec_origin``, so no hook file can claim it.
    bundled_audit: bool = False
    #: The kiro agents tree's revision pinned before its spec was read. In memory only.
    spec_revision: object = field(default=None, compare=False, repr=False)
    #: Copies folded into this hook to run once, each judged as its own. In memory only.
    joined: tuple = field(default=(), compare=False, repr=False)
    #: Copied into the spec from the host's hooks folder or config: no agent owns it.
    host_import: bool = False

    def to_dict(self) -> dict:
        data = asdict(self)
        data.pop("host_import", None)
        data.pop("spec_revision", None)
        data.pop("joined", None)
        data.pop("spec_origin", None)
        data.pop("max_output_size", None)
        data.pop("spec_name", None)
        data.pop("bundled_audit", None)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "ScriptHook":
        # Support legacy "pattern" field as fallback for "matcher"
        matcher = data.get("matcher", data.get("pattern", ""))
        skills_raw = data.get("skills", [])
        skills = skills_raw if isinstance(skills_raw, list) else []
        # Redact + truncate a persisted last_error on load: hooks.json is
        # operator-writable and an agent-written (or hand-edited) error can carry
        # a credential. It flows from_dict() -> /api/hooks -> the dashboard
        # InfoTip, so it is an output boundary and must be scrubbed here too, not
        # only at write time. Non-string values default to "".
        raw_last_error = data.get("last_error", "")
        last_error = (
            redact_via_context(raw_last_error)[:500]
            if isinstance(raw_last_error, str) and raw_last_error
            else ""
        )
        # Normalize the timeout on load. hooks.json is hand-editable and older
        # files predate the 1–300 bound, so a missing / non-int / out-of-range
        # value is clamped to a safe in-range value here rather than persisted
        # verbatim to later fire a 0-second (immediate) or unbounded timeout.
        # Deserialization is fail-soft on purpose (a malformed hook must load,
        # not abort the whole store); the raising `validate_hook_fields` is what
        # rejects a bad value at the create/update boundary. `event` is left as
        # written so an unknown event is visibly inert rather than silently
        # remapped.
        timeout = _normalize_hook_timeout(data.get("timeout", HOOK_TIMEOUT_DEFAULT))
        event = data.get("event", HOOK_EVENT_USER_PROMPT_SUBMIT)
        # Drop a matcher stored against an event no event fires, the same way the
        # timeout above is clamped. ``validate_hook_fields`` refuses that pairing at
        # the create/update boundary, and a hand-edited file can carry it anyway --
        # so keeping it would load a hook that cannot be edited or even disabled
        # without editing the file again, because update re-validates the MERGED
        # fields and would meet the stored matcher. Normalizing here means the store
        # never holds the combination and update never sees it. The matcher is the
        # part with no meaning on these events; the hook itself is kept.
        if matcher and event in HOOK_EVENTS_KAS_ONLY:
            logger.warning(
                "hook %s on %s carried a matcher; dropping it (no event fires this, "
                "so there is no payload to filter)",
                data.get("id", "?"),
                event,
            )
            matcher = ""
        # An unknown `matcher_mode` loads as glob, unlike an unknown event: glob is
        # what `_context_matches` runs any other mode as, so loading it as glob
        # changes nothing about how the hook matches. It also keeps the hook
        # editable, because `update` validates the MERGED fields and would
        # otherwise meet the stored value.
        matcher_mode = data.get("matcher_mode", "glob")
        if matcher_mode not in HOOK_MATCHER_MODES:
            logger.warning(
                "hook %s carried an unknown matcher_mode; loading it as glob",
                data.get("id", "?"),
            )
            matcher_mode = "glob"
        from kiro_crew.hook_scope import loaded_scope

        # Counters a fire adds to: a hand-edited string ``run_count`` made every
        # later fire raise on ``+= 1``, cutting off the other hooks of that fire.
        run_count = data.get("run_count", 0)
        if isinstance(run_count, float) and run_count.is_integer():
            run_count = int(run_count)
        if isinstance(run_count, bool) or not isinstance(run_count, int) or run_count < 0:
            run_count = 0
        last_run = data.get("last_run", 0.0)
        if isinstance(last_run, bool) or not isinstance(last_run, (int, float)):
            last_run = 0.0

        return cls(
            id=data.get("id", str(uuid.uuid4())[:8]),
            name=data.get("name", ""),
            event=event,
            matcher=matcher,
            matcher_mode=matcher_mode,
            command=data.get("command", ""),
            skills=[str(s) for s in skills if isinstance(s, str)],
            timeout=timeout,
            enabled=_script_hook_enabled_from(data),
            last_run=last_run,
            last_status=data.get("last_status", ""),
            last_error=last_error,
            run_count=run_count,
            scope_bot=loaded_scope(data, "scope_bot"),
            scope_folder=loaded_scope(data, "scope_folder"),
        )


# ── Script hook output caps ──
#
# ``await proc.communicate(...)`` buffers BOTH pipes in memory until EOF, so a
# buggy or hostile hook can emit unbounded stdout/stderr and OOM (or stall) the
# gateway for every session before the 500-char presentation limit is ever
# applied. ``run_script_hook`` instead drains each stream incrementally and keeps
# only the first ``_HOOK_STREAM_CAP_BYTES`` bytes, while continuing to read (and
# discard) the rest so the child can never block on a full pipe. The cap is
# generously above the 500-char field we surface, so
# the retained prefix is always enough to decode and truncate for display, yet
# small enough that a runaway hook cannot exhaust memory.
_HOOK_STREAM_CAP_BYTES = 64 * 1024
# How long a timed-out hook's killed tree may take to close its pipes and exit.
_HOOK_REAP_SECS = 5.0
# Marker appended to a decoded stream when its raw bytes exceeded the cap, so
# truncation is visible rather than silent.
_HOOK_TRUNCATION_MARKER = "\n…[output truncated]"


# ── Script Hook Store (persistence) ──

_HOOKS_FILE = "hooks.json"


# -- Global script hook store accessor --
# Set by dashboard server.py / handlers.py when the store is initialized.
# Allows any module (task_executor, llm_helpers, subagent) to fire script hooks
# without needing a reference to DashboardState.

_global_script_hook_store: ScriptHookStore | None = None


# Every function the owners define runs on this module's globals, so a patch of
# ``kiro_crew.hooks.<name>`` reaches it wherever it lives; see
# :mod:`kiro_crew.hook_runtime`. Run once, after this body has bound every name --
# including the two UNC root memos primed above, which stay here because a priming
# call to an owner function would run before this line and write its memo into the
# owner's namespace.
_facade_compose(
    globals(),
    (
        _owner_denied_commands,
        _owner_descriptor_identity,
        _owner_fire_gates,
        _owner_gate_spec_tiers,
        _owner_gate_table,
        _owner_gate_tiers,
        _owner_governance_gate,
        _owner_hook_dispatch,
        _owner_internal_reads,
        _owner_pinned_writes,
        _owner_safe_reads,
        _owner_script_validation,
        _owner_search_targets,
        _owner_stream_caps,
        _owner_tool_identity,
        _owner_windows_paths,
        _owner_hook_types,
        _owner_script_hooks,
        _owner_hook_manager,
    ),
)

# ``compose`` rebinds functions, not the generator a ``@contextmanager`` wraps, so the
# store's mutation guard is rebound here: a patch of ``kiro_crew.hooks.<name>`` reaches
# it as it reaches every other store method.
setattr(
    ScriptHookStore,
    "_atomic_mutation",
    contextmanager(
        _facade_rebind(vars(ScriptHookStore)["_atomic_mutation"].__wrapped__, globals())
    ),
)

# ``compose`` rebinds no function a closure holds, so the body each of the gate's two
# entry points wraps would keep reading its owner's globals. Each is wrapped again here,
# around its body rebound onto this module's globals, so a patch of
# ``kiro_crew.hooks.<name>`` reaches ``judge`` and ``on_tool_call`` too.
for _gate_entry in ("judge", "on_tool_call"):
    _gate_body = _facade_rebind(vars(HookManager)[_gate_entry].__wrapped__, globals())
    setattr(HookManager, _gate_entry, _fail_closed_on_gate_crash(_gate_body))
del _gate_entry, _gate_body


def _tier_app_browser_read_only(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """A read-only app's session calling the ``browser`` tool with an op that is not a read.

    Refused, never sent to a card (``permissions.browserReadOnly``): the conditions live in
    :func:`kiro_crew.apps.browser_sites.gate_refusal`, imported when a call reaches this
    row. The op route refuses the same ops for every caller; this row spares the card.
    """
    from kiro_crew.apps import browser_sites  # noqa: PLC0415 - off the listing path

    if not browser_sites.gate_refusal(facts):
        return None
    # Policy state, not a defect in the attempt: the app's manifest says read-only.
    return ToolHookResult.deny_policy(
        f"Blocked: {browser_sites.READ_ONLY_CODE}: {browser_sites.READ_ONLY_TEXT}"
    )


def _tier_app_browser_sites(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """An app's OWN dashboard slot calling the ``browser`` tool on its owner-approved sites.

    The conditions live in :func:`kiro_crew.apps.browser_sites.gate_grants`, imported
    when a call reaches this row, so no module of it is on an MCP listing's path. A grant
    vouches for the caller, so ``classifier_only`` skips it like the other grant rows.
    """
    if facts.classifier_only:
        return None
    from kiro_crew.apps import browser_sites  # noqa: PLC0415 - off the listing path

    if not browser_sites.gate_grants(facts):
        return None
    return ToolHookResult.auto_approve(identity_grant=True)


def _tier_app_own_tools(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """A first-party app's OWN agent calling a tool that same app's manifest declares.

    The conditions live in :func:`kiro_crew.apps.own_agent_tools.gate_grants`, imported
    when a call reaches this row. A grant vouches for the caller, so ``classifier_only``
    skips it like the other grant rows.
    """
    if facts.classifier_only:
        return None
    from kiro_crew.apps import own_agent_tools  # noqa: PLC0415 - off the listing path

    if not own_agent_tools.gate_grants(facts):
        return None
    return ToolHookResult.auto_approve(identity_grant=True)


def _tier_spec_parent_limits(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """A KAS sub-agent run's call that an agent above it is refused: refuse it too.

    The four limit rows above, run once per ``ToolCall.spec_parent_limits`` record
    (:func:`kiro_crew.platform.spec_parent_gate.refusal`). Only ever refuses. A call
    no record refuses and one cannot decide loses the run's own spec grants for the
    rows below (``spec_parent_gate.withhold_undecided``), so it asks as the parent's does.
    """
    if not facts.call.spec_parent_limits:
        return None
    from kiro_crew.platform import spec_parent_gate  # noqa: PLC0415 - rare path

    rows = (
        _tier_spec_shell_allowlist,
        _tier_spec_write_allowlist,
        _tier_spec_denies,
        _tier_spec_unjudged_denies,
    )
    verdict = spec_parent_gate.refusal(facts, tier, rows)
    if verdict is None:
        spec_parent_gate.withhold_undecided(facts, _spec_builtin_names(facts.call))
    return verdict


# The tool gate, row by row, in the order ``HookManager.judge`` runs it. Built after
# ``compose`` so each row holds the rebound tier function, which reads this module's
# globals -- built before it, a row would keep the owner's original, and a patch of
# ``hooks.<name>`` would not reach the tier. The kinds are monotone (every deny before
# every grant, the classifier last). What each tier checks is documented on its body
# in :mod:`kiro_crew.hook_runtime.gate_tiers` and ``gate_spec_tiers``.
GATE_TIERS: tuple[GateTier, ...] = (
    GateTier("unverifiable-shell", "deny", _tier_unverifiable_shell),
    GateTier(
        "targets",
        "deny",
        _tier_targets,
        rules=(
            GateRule("sensitive-path", _rule_sensitive_path),
            GateRule("sensitive-bash", _rule_sensitive_bash, "is_sensitive_bash_command"),
            GateRule("exfil", _rule_exfil, "audit_bash_exfiltration"),
        ),
    ),
    GateTier("param-paths", "deny", _tier_param_paths),
    GateTier("write-protected", "deny", _tier_write_protected),
    GateTier("deny-rules", "deny", _tier_deny_rules, "is_denied"),
    GateTier("mcp-auto-deny", "deny", _tier_mcp_auto_deny),
    GateTier("search-target", "deny", _tier_search_target),
    GateTier("governance", "deny_policy", _tier_governance),
    GateTier("spec-shell-allowlist", "deny_policy", _tier_spec_shell_allowlist),
    GateTier("spec-write-allowlist", "deny_policy", _tier_spec_write_allowlist),
    GateTier("spec-denies", "deny_policy", _tier_spec_denies),
    GateTier("spec-unjudged-denies", "deny_policy", _tier_spec_unjudged_denies),
    GateTier("spec-parent-limits", "deny_policy", _tier_spec_parent_limits),
    GateTier("app-browser-read-only", "deny_policy", _tier_app_browser_read_only),
    GateTier("app-own-server", "grant", _tier_app_own_server),
    GateTier("app-own-tools", "grant", _tier_app_own_tools),
    GateTier("app-browser-sites", "grant", _tier_app_browser_sites),
    GateTier("operator-grants", "grant", _tier_operator_grants),
    GateTier("spec-builtin-grant", "grant", _tier_spec_builtin_grant),
    GateTier("batch-guard-grant", "grant", _tier_batch_guard_grant),
    GateTier("desktop-drawing", "grant", _tier_desktop_drawing),
    GateTier("quiet-end", "grant", _tier_quiet_end),
    GateTier("read-only", "classify", _tier_read_only),
)

#: Why ``GATE_TIERS`` is not a sound gate table (``gate_tier_problems``), checked once
#: as this module loads; empty for the shipped table. A problem is not RAISED here: an
#: import-time refusal fails every test at collection, the one that names the problem
#: included. ``HookManager.judge`` refuses every call instead (fail closed), and
#: ``test/test_gate_tiers.py`` names the problem.
_GATE_TABLE_PROBLEMS: tuple[str, ...] = tuple(gate_tier_problems(GATE_TIERS))
if _GATE_TABLE_PROBLEMS:
    logger.error(
        "hooks.GATE_TIERS is not a sound gate table, so every tool call is refused: %s",
        "; ".join(_GATE_TABLE_PROBLEMS),
    )

# The checks of ``GATE_TIERS`` that judge a shell command line, as (tier name,
# ``kiro_crew.security`` attribute), in table order: ``shell_rules(GATE_TIERS)``
# written out. A LITERAL on purpose -- ``scripts/deny_diff.py`` reads it from this
# file with ``ast.literal_eval``, because the denial differential's parent process
# never imports the product it compares. No path rule: the gate reads a PATH there
# and a shell command is command text, which the gate deliberately does not match
# paths in (the OS sandbox holds the credential stores away from the shell).
# ``test/test_gate_tiers.py`` pins it equal to the projection.
SHELL_DENY_TIERS: tuple[tuple[str, str], ...] = (
    ("sensitive-bash", "is_sensitive_bash_command"),
    ("exfil", "audit_bash_exfiltration"),
    ("deny-rules", "is_denied"),
)
