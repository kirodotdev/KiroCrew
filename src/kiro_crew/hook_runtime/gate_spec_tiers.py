"""The gate tiers that read the agent spec: what a KAS session's own configuration lets
a built-in do.

``toolsSettings`` can name the commands, the paths and the tools an agent may use. The
rows here refuse a call outside them (``_tier_spec_shell_allowlist``,
``_tier_spec_write_allowlist``, ``_tier_spec_denies``, ``_tier_spec_unjudged_denies``)
and answer one inside them (``_tier_spec_builtin_grant``, through
:func:`grant_spec_builtin`). The other rows, and :class:`GateFacts`, are in
:mod:`kiro_crew.hook_runtime.gate_tiers`; the order of all of them is
``hooks.GATE_TIERS``.

Composed onto ``kiro_crew.hooks`` like every owner of :mod:`kiro_crew.hook_runtime`: the
bodies read the facade's globals at call time.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.hooks import (
        _APPROVER_PRESENT,
        GateFacts,
        GateTier,
        SpecBuiltinAllow,
        ToolCall,
        ToolHookResult,
        _operator_confirms,
        builtin_names,
        command_invokes_git,
        edit_target_candidates,
        is_edit_call,
        is_read_only_bash,
        policy_aliases,
        share_read_needs_card,
        target_paths,
    )


def _spec_builtin_names(call: ToolCall) -> tuple[str, ...]:
    """Every name a KAS built-in call answers to on the grant plane (``tool_names.builtin_names``)."""
    return builtin_names(call.mcp_tool)


def _spec_command_granted(call: ToolCall, names: tuple[str, ...]) -> bool:
    """Whether a spec's ``toolsSettings.shell.allowedCommands`` grants this call.

    Only a shell call (kiro-cli's ``execute_bash`` among its names) with its
    command recovered by the host and plain once its plain redirects are taken off,
    or a chain of plain commands, each of
    which one of ``spec_granted_commands`` matches whole
    (:func:`_command_matches_any`), as kiro-cli anchors each entry at both ends. Each entry is read
    by :mod:`kiro_crew.platform.allowed_commands`, which accepts only the syntax
    both engines read alike and matches it in linear time; any other grants nothing.
    Every file a redirect opens must pass Crew's floors
    (:func:`kiro_crew.platform.redirect_floor.redirects_clear`), and, where a person
    can answer, one the read-only row's share test (:func:`share_read_needs_card`)
    leaves to the card, whole or after a ``::`` (PowerShell's ``FileSystem::``),
    keeps the prompt.
    """
    if not call.spec_granted_commands or "execute_bash" not in names or not call.is_shell:
        return False
    from kiro_crew.platform.redirect_floor import redirects_clear

    return _command_matches_any(call.command, call.spec_granted_commands) and redirects_clear(
        call.command,
        call.spec_write_cwd,
        lambda target: _APPROVER_PRESENT.get()
        and any(
            share_read_needs_card(name, project_dir=call.session_cwd)
            for name in (target, target.rsplit("::", 1)[-1])
        ),
    )


def _spec_write_granted(call: ToolCall, names: tuple[str, ...]) -> bool:
    """Whether a spec's write ``allowedPaths`` grants this call.

    Only a file write (kiro-cli's ``fs_write`` among its names, so never a
    deny-only alias such as ``delete_file``) whose every target one of
    ``spec_granted_paths`` covers, as written and symlink-resolved
    (:func:`_write_target_uncovered`, the ``spec-write-allowlist`` row's own
    reading). A write whose targets cannot all be read grants nothing.
    """
    if not call.spec_granted_paths or "fs_write" not in names:
        return False
    candidates = edit_target_candidates(call.raw_params, call.diff_path, tool_kind=call.kind)
    if candidates.truncated or candidates.unanchored or not candidates:
        return False
    return all(
        _write_target_uncovered(target, call.spec_granted_paths, call.spec_write_cwd) is None
        for target in candidates
    )


def _spec_read_granted(call: ToolCall, names: tuple[str, ...]) -> bool:
    """Whether a spec's read ``allowedPaths`` grants this call.

    Only KAS's ``read_file`` (kiro-cli's ``fs_read`` among its names) with exactly
    one target, which one of ``spec_granted_read_paths`` covers as written and
    symlink-resolved (:func:`_write_target_uncovered`), and which is a file now.
    The last check keeps the read to that file: on a miss ``read_file`` retries
    another name (a leading folder dropped, a whitespace variant beside it) that
    no entry was checked against. KAS expands only ``~`` and ``~/``, so a
    ``~user`` target grants nothing. Any other read keeps its prompt.
    """
    if not call.spec_granted_read_paths or "fs_read" not in names:
        return False
    if call.mcp_tool != "read_file":
        return False
    targets = target_paths(call.raw_params)
    if targets.truncated or len(targets) != 1:
        return False
    target = targets[0]
    if target.startswith("~") and target != "~" and not target.startswith("~/"):
        return False
    patterns, cwd = call.spec_granted_read_paths, call.spec_write_cwd
    if _write_target_uncovered(target, patterns, cwd) is not None:
        return False
    # shortcut: a file removed between this check and KAS's read lets the retry
    # run; upgrade if KAS ever reads the approved path only.
    return os.path.isfile(os.path.join(cwd, os.path.expanduser(target)))


def _spec_command_composed(call: ToolCall, names: tuple[str, ...], patterns: Sequence[str]) -> bool:
    """Whether a shell call is kept from *patterns* only by its shell composition
    (:func:`kiro_crew.platform.allowed_commands.composition_blocks_match`). It only
    explains a prompt or a refusal; it never grants."""
    if not patterns or "execute_bash" not in names or not call.is_shell:
        return False
    from kiro_crew.platform import allowed_commands

    return allowed_commands.composition_blocks_match(tuple(patterns), call.command)


def _command_matches_any(command: str | None, patterns: Sequence[str]) -> bool:
    """Whether *command* is plain
    (:func:`kiro_crew.platform.allowed_commands.plain_command`: no redirect or
    substitution character anywhere, no ``( ) { }`` outside a quoted argument), or
    a chain of plain commands joined by ``&&``, ``||``, ``;`` or ``|``
    (:func:`kiro_crew.platform.allowed_commands.chain_commands`), and one of
    *patterns*, each read by :mod:`kiro_crew.platform.allowed_commands`, matches
    EVERY command of it whole. ``None`` (no recovered command) matches nothing."""
    from kiro_crew.platform import allowed_commands

    return allowed_commands.chain_matches_all(tuple(patterns), command)


def _tier_spec_shell_allowlist(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """A spec's ``toolsSettings.shell.denyByDefault`` on a harness that does not
    read it (KAS, claude): refuse an unlisted command.

    On kiro-cli such a spec refuses every shell command its ``allowedCommands``
    do not match. KAS and claude have no rule for it, so the KAS session handle and
    the claude direct client stamp the spec's usable patterns (then each entry Kiro
    Crew cannot read, which matches nothing and which the refusal names) on their
    own agent's permission requests
    (``AcpEvent.spec_shell_allowlist``; ``None`` when the spec does not set it, a
    sub-session's request carries ``None`` too, a native KAS or claude
    sub-agent's the parent's), and this row
    refuses a shell call (kiro-cli's ``execute_bash`` among its names, no MCP
    server behind it) unless its recovered command passes the same match the
    ``spec-builtin-grant`` row grants by (:func:`_spec_command_granted`: plain, or
    a chain whose every command one pattern matches whole, :func:`_command_matches_any`). A deny, so it holds on every approval policy,
    ``AUTO_APPROVE`` included, and whatever grant row would follow.

    A ``deny_policy``: the refusal is the spec's state, not a defect in the call,
    so it does not count toward a cron's auto-pause. It only ever refuses.
    """
    call = facts.call
    allowlist = call.spec_shell_allowlist
    if allowlist is None or call.mcp_server:
        return None
    if not call.is_shell and "execute_bash" not in _spec_builtin_names(call):
        return None
    if _command_matches_any(call.command, allowlist):
        return None
    if call.spec_shell_readonly and _command_is_read_only(call.command):
        # `autoAllowReadonly: true`: kiro-cli runs a read-only command its
        # allowlist does not match. It goes on to the rows below, where the
        # read-only row answers it, and nothing a deny row refused comes back.
        return None
    if _spec_command_composed(call, ("execute_bash",), allowlist):
        return ToolHookResult.deny_policy(
            "Blocked by this agent's spec: its shell settings set denyByDefault "
            "and this command matches allowedCommands, but a chain (&&, ||, ;, |) matches only "
            "when every command in it does and it holds no quote, backslash, non-ASCII "
            "character or --%, and $(), backticks or a redirect before the command never "
            "match. "
            "Run the script alone, or move the pipeline into the script."
        )
    from kiro_crew.platform import allowed_commands

    # The projection carries each entry Kiro Crew cannot read; it matched nothing
    # above, and naming it is all an unattended run's record can show of it.
    return ToolHookResult.deny_policy(
        "Blocked by this agent's spec: its shell settings set denyByDefault "
        "and the command matches none of its allowedCommands"
        + allowed_commands.unreadable_note(tuple(allowlist))
    )


def _command_is_read_only(command: str | None) -> bool:
    """Whether *command* is one the read-only row answers: recovered, not running
    git, and read-only by the bash classifier (:func:`_tier_read_only`)."""
    if not command:
        return False
    return not command_invokes_git(command) and is_read_only_bash(command)


def _is_spec_write_call(call: ToolCall) -> bool:
    """Whether *call* is a file write of a KAS built-in: on the write plane
    (:func:`is_edit_call`), or kiro-cli's ``fs_write`` among its names, deny-only
    aliases included (KAS's ``delete_file``); or of a claude one by its stated name."""
    if is_edit_call(call.kind, call.diff_path) or call.stated_file_write:
        return True
    return "fs_write" in _spec_builtin_names(call) or "fs_write" in policy_aliases(call.mcp_tool)


def _write_target_uncovered(target: str, patterns: Sequence[str], cwd: str) -> str | None:
    r"""Why the write *target* is not covered by *patterns*, or ``None`` when it is.

    ``~`` is expanded, as kiro-cli expands it, and a relative target is joined to
    *cwd*, the session's own directory, which KAS resolves it against; with no
    absolute *cwd* a relative target is not covered. Both the target as written
    (normalized) and every symlink-resolved spelling of it must be covered, so a
    link inside an allowed directory cannot carry the write out. The resolution
    runs on the target before any ``..`` is folded, so ``link/..`` is followed the
    way the filesystem follows it. Only when a spelling is not covered are the
    entries' own directory parts resolved, as kiro-cli canonicalizes each entry,
    so an entry written through a link still covers its real directory.
    Resolution is bounded: one that does not complete, or fails, leaves the
    target uncovered. On Windows a local-drive alias (``\\?\C:\...``) is judged as its plain
    spelling only when Win32 reads that spelling as written, so both open one file; UNC never."""
    from kiro_crew.platform import allowed_paths, spec_denied_gate
    from kiro_crew.security.paths_resolver import (
        PathResolutionStalled,
        _fold_same_file_alias,
        _resolved_forms_bounded,
    )

    expanded = _fold_same_file_alias(os.path.expanduser(target), loopback=False)
    if spec_denied_gate.drive_relative(expanded):
        return "it is relative to its drive's current directory, not the session directory"
    if not os.path.isabs(expanded):
        if not os.path.isabs(cwd):
            return "it is a relative path and the session directory is unknown"
        expanded = os.path.join(cwd, expanded)
    lexical = os.path.normpath(expanded)
    if not patterns:
        return "none of its allowedPaths covers it"
    try:
        resolved = _resolved_forms_bounded(expanded)
    except PathResolutionStalled:
        return "its symlinks could not be resolved in time"
    if not resolved:
        return "its symlinks could not be resolved"
    forms = [lexical, *sorted(resolved)]
    uncovered = [form for form in forms if not allowed_paths.covered(patterns, form)]
    if not uncovered:
        return None
    # The target may sit under an entry spelled through a symlink (the home
    # directory, or a session directory reached through a link): kiro-cli
    # canonicalizes each entry it builds, so the entries' directory parts are
    # resolved too, here and only for a write the entries as written do not cover.
    real_patterns: list[str] = list(patterns)
    real_by_prefix: dict[str, set[str]] = {}
    for pattern in patterns:
        prefix = allowed_paths.literal_prefix_dir(pattern)
        if prefix not in real_by_prefix:
            try:
                real_by_prefix[prefix] = _resolved_forms_bounded(prefix)
            except PathResolutionStalled:
                return "its allowedPaths' symlinks could not be resolved in time"
        real_prefixes = real_by_prefix[prefix]
        rest = pattern[len(prefix) :].lstrip("/")
        for real in real_prefixes:
            real = allowed_paths.to_glob_path(real)
            if real == prefix or not allowed_paths.is_absolute(real):
                continue
            joined = allowed_paths.join(real, rest) if rest else real
            twin = allowed_paths.anchor(joined, "", "")
            if twin is not None:
                real_patterns.append(twin)
    if not allowed_paths.covered(real_patterns, lexical):
        return "none of its allowedPaths covers it"
    if not all(allowed_paths.covered(real_patterns, form) for form in uncovered):
        return "it resolves through a symlink to a path none of its allowedPaths covers"
    return None


def _tier_spec_write_allowlist(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """A spec's ``toolsSettings.fs_write.fallbackAction: "deny"`` on a harness that
    does not read it (KAS, claude): refuse an uncovered write, a relative target
    judged under ``spec_write_cwd``.

    On kiro-cli such a spec refuses every file write its ``allowedPaths`` do not
    cover, instead of asking. KAS and claude have no rule for it, so the KAS session
    handle and the claude direct client stamp the spec's usable entries, anchored
    at the session's directory, on their own agent's permission requests (``AcpEvent.spec_write_allowlist``; ``None`` when
    the spec does not set it, and on a sub-session's request; a native KAS or
    claude sub-agent's carries the parent's), and this row refuses a file write (:func:`_is_spec_write_call`, no
    MCP server behind it) unless every target it names is covered
    (:func:`_write_target_uncovered`, matched by
    :mod:`kiro_crew.platform.allowed_paths`). A write whose targets cannot all be
    read (none named, a truncated walk, a relative diff path) is refused too. A
    deny, so it holds on every approval policy, ``AUTO_APPROVE`` included.

    A ``deny_policy`` like ``spec-shell-allowlist``: the refusal is the spec's
    state, so it does not count toward a cron's auto-pause. It only ever refuses;
    a covered write goes on to the rows below and still prompts.
    """
    call = facts.call
    allowlist = call.spec_write_allowlist
    if allowlist is None or call.mcp_server or not _is_spec_write_call(call):
        return None
    prefix = "Blocked by this agent's spec: its write settings set fallbackAction to deny and "
    candidates = edit_target_candidates(call.raw_params, call.diff_path, tool_kind=call.kind)
    if candidates.truncated or candidates.unanchored or not candidates:
        return ToolHookResult.deny_policy(prefix + "the write's target path could not be read")
    for target in candidates:
        why = _write_target_uncovered(target, allowlist, call.spec_write_cwd)
        if why is not None:
            return ToolHookResult.deny_policy(f"{prefix}{why}: {target}")
    return None


def _tier_spec_denies(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """A KAS spec's checked ``deniedCommands`` / write ``deniedPaths``: refuse a call
    of the session's own agent that one names, on every approval policy
    (:mod:`kiro_crew.platform.spec_denied_gate`). Only ever refuses."""
    from kiro_crew.platform.spec_denied_gate import spec_denies_refusal

    reason = spec_denies_refusal(facts.call, _spec_builtin_names(facts.call))
    return None if reason is None else ToolHookResult.deny_policy(reason)


def _tier_spec_unjudged_denies(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """A Bot worker's ``deniedCommands`` entries that neither KAS nor the gate can
    judge: refuse that agent's shell calls that are not read-only.

    The KAS projection records them for a Bot's worker only
    (``kas_spec_denies.with_unjudged_denies``), and the session handle stamps them
    on its own agent's requests and a native KAS sub-agent's
    (``AcpEvent.spec_unjudged_denies``; empty on every other session and on a
    sub-session's request). A worker runs under its Bot's
    Permissions, and under Trust an ask is answered for the person, so an entry
    nobody can check must not reach an ask: this row refuses a shell call (kiro-cli's
    ``execute_bash`` among its names, no MCP server behind it) unless its recovered
    command is one the read-only row answers (:func:`_command_is_read_only`), which
    no such entry blocks. Gate-only entries carry a conditional flag in the record and
    hold unless ``spec_denied_gate.shell_denies_match`` returns a definite
    no-match. The earlier ``spec-denies`` row uses that same judge to refuse
    matches. A deny holds on every policy.

    shortcut: an entry with a regex alternation (``(\\s|$)``) is unjudged; teach
    ``allowed_commands.parse`` alternation inside a group to refuse only matches.
    """
    call = facts.call
    unjudged = call.spec_unjudged_denies
    if not unjudged or call.mcp_server:
        return None
    if not call.is_shell and "execute_bash" not in _spec_builtin_names(call):
        return None
    if _command_is_read_only(call.command):
        return None
    from kiro_crew.agent_sdk.kas_tool_view import unjudged_denies_for_command

    unjudged = unjudged_denies_for_command(unjudged, call.command)
    if not unjudged:
        return None
    # The first three are named and the rest counted. A literal: the tiers run on
    # ``hooks``' globals (``compose``), where a module constant here is unbound.
    named = ", ".join(unjudged[:3])
    more = len(unjudged) - 3
    return ToolHookResult.deny_policy(
        "Blocked by this agent's spec: Kiro Crew cannot check some of its "
        f"deniedCommands ({named}{f' and {more} more' if more > 0 else ''}), "
        "so this command cannot run on the Bot's worker"
    )


def _tier_spec_builtin_grant(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """A KAS built-in the session's agent spec grants in ``allowedTools``.

    On kiro-cli such a grant means no prompt. On KAS the projection keeps the shell
    and filesystem families at ``ask`` (``kas_permissions.WITHHELD_FROM_AUTO_APPROVE``):
    an allow rule would make KAS run the call without a permission request, so the
    tiers above would never see it. Kept at ``ask``, every call reaches this gate,
    and this row is Crew answering it on the spec's behalf.

    Placed AFTER every deny tier and governance, so the deny floor, the
    sensitive-path and write-protected checks and the governance ceiling have
    already run and any of them still refuses. What this row adds is only the
    grant, and only when all of these hold:

    * not ``classifier_only``: like the other grant rows it vouches for the caller,
      not for what the call does, so an unattended READ_ONLY surface ignores it;
    * the call is a KAS built-in by HOST-TRUSTED identity -- ``kas_builtin_ids``,
      ``identity_trusted``, a stamped tool id and no MCP server behind it -- never
      by its model-authored title;
    * one of :func:`_spec_builtin_names` is in ``spec_granted_builtins``, which the
      session handle wrote from the batch it registered for the session's own
      agent (a sub-session's request carries none);
    * the governance ceiling in this judgement's own context snapshot has no
      opinion on any of those names, and no configured profile could govern them
      (``governance.may_grant_builtin_at_gate``, which fails closed), and no
      operator ``confirm_tools`` pattern names the call. The projection asked the
      same question once at session start; a ceiling installed since then
      withholds the grant from the next call on.

    A shell call reaches here only with its command recovered: the first row denies
    one whose command it could not read. The surface's own checks that follow an
    auto-approve still run: the name-grant shim, and PreToolUse script hooks where the
    surface fires them.

    The body is :func:`grant_spec_builtin` with no extra condition.
    """
    return grant_spec_builtin(facts)


def grant_spec_builtin(
    facts: GateFacts, *, allow: SpecBuiltinAllow | None = None
) -> ToolHookResult | None:
    """Crew's answer to a KAS permission request for a spec-granted built-in.

    The shared helper for every grant Crew makes inside the gate on a KAS built-in
    the policy kept at ``ask``. Called from a ``grant`` row, so every deny row and
    governance have already run on the call; the conditions of
    :func:`_tier_spec_builtin_grant` are checked here, and *allow*, when given, is
    asked LAST with the facts and the call's names (:func:`_spec_builtin_names`).
    It can only withhold: ``False`` (or an exception, which the gate's crash guard
    turns into a refusal) leaves the call to the next row and the prompt. Returns
    ``ToolHookResult.auto_approve()`` or ``None``.
    """
    if facts.classifier_only:
        return None
    call = facts.call
    granted = call.spec_granted_builtins
    if not (
        granted
        or call.spec_granted_commands
        or call.spec_denied_grant
        or call.spec_granted_paths
        or call.spec_granted_read_paths
    ):
        return None
    if not call.kas_builtin_ids or not call.identity_trusted:
        return None
    if call.mcp_server or not call.mcp_tool:
        return None
    names = _spec_builtin_names(call)
    from kiro_crew.platform.spec_denied_gate import denied_grant_applies

    if (
        not any(name in granted for name in names)
        and not _spec_command_granted(call, names)
        and not denied_grant_applies(call, names)
        and not _spec_write_granted(call, names)
        and not _spec_read_granted(call, names)
    ):
        if _spec_command_composed(call, names, call.spec_granted_commands):
            from kiro_crew.platform.allowed_commands import COMPOSITION_NOTICE

            facts.ask_note = COMPOSITION_NOTICE
        return None
    from kiro_crew.platform.governance import may_grant_builtin_at_gate

    ceiling = getattr(facts.ctx, "governance", None)
    if not all(may_grant_builtin_at_gate(name, ceiling) for name in names):
        return None
    if _operator_confirms(facts, names):
        return None
    if allow is not None and not allow(facts, names):
        return None
    return ToolHookResult.auto_approve()
