"""Agent and harness rows of ``kirocrew doctor``.

Crew member names and memory bindings, config surfaces that still name a
deprecated agent spec, the optional Claude Code and Codex backends, and one
sign-in row per selectable harness. Names the doctor imports, and the host probes
``cli_doctor_parts/host_probes.py`` holds, are read through :mod:`kiro_crew.cli_doctor`
at call time, so a patch there reaches these sections.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from kiro_crew import cli_doctor
from kiro_crew.doctor_checks import confinement, render

if TYPE_CHECKING:
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.config.sections import KiroCrewAgentConfig


#: Printed by the two member sections when the redaction policy that decides
#: dispatchability cannot be consulted. Doctor is the one command that runs on a
#: host whose platform failed to compose (``cli.py`` exempts it from the
#: fail-closed re-raise), and ``is_dispatchable_member_name`` reaches
#: ``platform.context.redact_via_context``, which re-raises that failure rather
#: than degrade. The Platform section already reports the composition error as
#: the blocking issue, so these sections say "not checked" and move on instead
#: of aborting the report -- or double-counting the same issue.
_MEMBER_NAMES_NOT_CHECKED = (
    "  ⚠️  not checked: the platform did not compose, so stored Bot names "
    "cannot be vetted (see the Platform section above)"
)


def _member_dispatchability(cfg: KiroCrewConfig) -> dict[str, bool] | None:
    """Dispatchability per configured member, or ``None`` when it cannot be decided.

    ``None`` -- never a partial dict -- when the redaction policy is unavailable:
    a member whose eligibility is unknown must not be printed by name, because
    the redaction that would have masked a credential-shaped one is exactly what
    failed. The two member sections fail closed on disclosure by skipping.
    """
    try:
        return {name: cli_doctor.is_dispatchable_member_name(name) for name in cfg.agents}
    except cli_doctor.PlatformCompositionError:
        return None
    except Exception:  # noqa: BLE001 -- doctor must survive a broken setup
        return None


def _doctor_member_dispatchability(cfg: KiroCrewConfig, issues: list[str]) -> None:
    """Report non-dispatchable stored member names without printing them."""
    dispatchable = _member_dispatchability(cfg)
    if dispatchable is None:
        print("\nCrew Member Names")
        print(_MEMBER_NAMES_NOT_CHECKED)
        return
    count = sum(1 for ok in dispatchable.values() if not ok)
    if not count:
        return
    noun = "name" if count == 1 else "names"
    print("\nCrew Member Names")
    print(f"  count:       {count} stored Bot {noun} cannot reach a model")
    print("               Open Crew Manager and create a replacement with a safe name.")
    print("               If needed, make the replacement the default. Then delete the old member.")
    print("               The replacement gets a new member identity. The old member's DM")
    print("               history stays under its old key and is not transferred automatically.")
    issues.append("stored Bot names are not dispatchable")


def _missing_v1_store_remedy(cfg: KiroCrewConfig, member: str, store: object) -> str:
    """The create command for a V1 binding whose only defect is a missing store directory."""
    from kiro_crew.memory_stores import (
        DEFAULT_MEMORY_STORE,
        create_store_remedy,
        memory_store_dir_for,
        require_member_memory_store,
    )

    if not isinstance(store, str) or store == DEFAULT_MEMORY_STORE:
        return ""
    record = cfg.memory_stores.get(store)
    if record is None or getattr(record, "memory_version", None) != 1:
        return ""
    try:
        require_member_memory_store(cfg, member, require_directory=False)
        if os.path.lexists(memory_store_dir_for(store)):
            return ""
    except Exception:  # noqa: BLE001 -- a different defect; no create step fixes it
        return ""
    return create_store_remedy(store)


def _doctor_member_memory_bindings(cfg: KiroCrewConfig, issues: list[str]) -> None:
    """Check every configured member's existing binding without initializing memory."""
    from kiro_crew.memory_stores import (
        LEGACY_MEMBER_STORE_REMEDY,
        legacy_member_store_states,
        require_member_memory_store,
    )

    # A V2 store with no owner_member_id predates member identities, and a member
    # store whose declaration an older build's save stripped back to V1 has lost
    # them. The start-of-
    # process upgrade repairs the ones it can attribute to exactly one member;
    # doctor itself repairs nothing (it is exempt from that prologue so it can
    # report the stores), so a repairable store is reported as pending through
    # the one member bound to it -- the resolver refuses it today, but nothing is
    # broken -- and a refused one carries the upgrade's own reason and remedy.
    legacy = legacy_member_store_states(cfg)
    print("\nMember Memory Bindings")
    if not cfg.agents:
        print("  (no configured members)")
    dispatchable = _member_dispatchability(cfg)
    if dispatchable is None:
        # Every binding line below names its member; with no way to vet the
        # names, none of them may be printed.
        print(_MEMBER_NAMES_NOT_CHECKED)
        return
    for name, member in cfg.agents.items():
        if not dispatchable[name]:
            # The dispatchability report counts this record without naming it;
            # building the binding string here would disclose the stored name.
            continue
        store = getattr(member, "memory_store", None)
        binding = f"{render._safe_display(name)} -> {render._safe_display(store)}"
        if isinstance(store, str) and store in legacy and not legacy[store]:
            print(
                f"  {binding}: no member identity yet; the next gateway start or "
                "CLI command upgrades it automatically"
            )
            continue
        try:
            require_member_memory_store(cfg, name, require_directory=True)
        except Exception as exc:  # noqa: BLE001 -- one broken member must not hide healthy peers
            print(f"  {binding}: unavailable ({render._safe_display(str(exc))})")
            issues.append(f"member memory binding unavailable: {binding}")
            remedy = _missing_v1_store_remedy(cfg, name, store)
            if remedy:
                print(f"               To fix: {render._safe_display(remedy)}.")
        else:
            print(f"  {binding}: valid binding")
            if name == cfg.default_agent and isinstance(store, str) and store != "default":
                # The default crewmate alias may carry a store of its own. A
                # plain session (no crewmate picked) runs the default TEMPLATE on
                # Global and does not read this store; it is reached in the
                # crewmate's DM thread or by picking the crewmate for a chat.
                # Said here, beside the binding, so the operator who moved the
                # default crewmate onto its own memory knows where it applies.
                print(
                    "               plain sessions use the default template on Global "
                    "memory; this store is used only in this Bot's DM and in "
                    "chats where you pick it"
                )
    for store, reason in legacy.items():
        if not reason:
            # Dispatchable owners report pending stores above. Unsafe owners are
            # counted without names in the Crew Member Names section.
            continue
        print(
            f"  store {render._safe_display(store)}: no member identity and not upgradable "
            f"({render._safe_display(reason)}); to repair it, {LEGACY_MEMBER_STORE_REMEDY}"
        )
        issues.append(f"member memory store without identity: {render._safe_display(store)}")


# kiro-cli is the DEFAULT agent backend; the claude-agent-acp binary below belongs
# to Claude Code, which is also selectable. Doctor reports it as an optional
# backend unless a selected role runs it, and the verdict comes from
# ``agent_sdk.probe_backend`` so doctor and the dashboard cannot give different answers.
_CLAUDE_ACP_BIN = "claude-agent-acp"


def _open_slot_agent_names() -> list[tuple[str, str]]:
    """``(slot key, agent name)`` for every open dashboard tab persisting one.

    Read-only + best-effort: reads ``open_slots.json`` and each open slot's
    transcript metadata line off disk (no running gateway needed), returning an
    empty list on any error. Slot keys pass through the restore path's own
    sanitizer before they reach path construction -- the file is
    attacker-writable, and doctor must not accept a key the restore path would
    reject.
    """
    try:
        from kiro_crew.dashboard.chat_persistence import (
            _read_open_slots_keys,
            _sanitize_open_slot_key,
        )
        from kiro_crew.dashboard.chat_utils import slot_transcript_key
        from kiro_crew.history import ConversationLog

        log = ConversationLog()
        out: list[tuple[str, str]] = []
        for raw in _read_open_slots_keys():
            key = _sanitize_open_slot_key(raw)
            if not key:
                continue
            # slot_transcript_key, not _history_key_for: a channel-born tab's
            # slot key (e.g. slack_<ts>) already addresses its transcript, and
            # an unconditional dashboard: prefix would read a nonexistent file
            # and silently skip that tab.
            agent = log.get_metadata(slot_transcript_key(key)).get("agent")
            if isinstance(agent, str) and agent:
                out.append((key, agent))
        return out
    except Exception:
        cli_doctor.logger.debug("doctor: open-slot agent scan failed", exc_info=True)
        return []


def is_shipped_alias_entry(crew_name: str, crew: KiroCrewAgentConfig) -> bool:
    """True for the crew entry the agent sync writes for a shipped deprecated alias.

    That entry is recorded with source "builtin" and binds the alias to itself,
    so the user has nothing to rename there: the alias and its row in
    ``DEPRECATED_AGENT_SPECS`` are deleted together on the deprecation
    schedule. A builtin-sourced entry bound to anything else (the first
    crewmate, a rebound spec) is the user's binding and still reports.
    """
    from kiro_crew.agent import DEPRECATED_AGENT_SPECS

    return (
        crew.source == "builtin"
        and crew.kiro_agent == crew_name
        and crew_name in DEPRECATED_AGENT_SPECS
    )


def _doctor_deprecated_agent_specs(cfg: KiroCrewConfig, issues: list[str]) -> None:
    """Report configs that still name a deprecated agent spec.

    A deprecated spec (``DEPRECATED_AGENT_SPECS`` in
    ``agent_materialization/conductor_agents.py``) still resolves for one
    release, so a config surface naming it -- a cron job, a
    crew binding, an open chat slot, or one of the config's own agent
    selectors -- keeps working today and breaks with ``Mode not found`` at
    dispatch time once the alias is deleted. Each finding names the replacement so the owner
    can migrate inside the window.

    Silent when nothing names one: the installed alias spec by itself is
    expected (the gateway installs it every boot), not a finding.
    """
    from kiro_crew.agent import DEPRECATED_AGENT_SPECS
    from kiro_crew.cron import job_agent_names_from_disk

    # (holder description, deprecated name, replacement). Holder text is
    # user/LLM-writeable (crew names, job names, slot keys) so it goes through
    # _safe_display; the matched name and its replacement are keys and values
    # of our own table, so they print as-is.
    findings: list[tuple[str, str, str]] = []

    # A cron job, chat slot, or config selector may name a CREW rather than a
    # kiro agent spec; the crew row owns that report, so those names are
    # skipped on the leaf surfaces rather than double-flagged through the
    # crew's binding. The shipped alias entry is not reported (see below), so
    # it shields nothing: a user's cron naming the alias is still flagged.
    crew_names = {n for n, c in cfg.agents.items() if not is_shipped_alias_entry(n, c)}

    def _add(holder: str, name: object, *, skip_crews: bool = True) -> None:
        # config.json is hand-editable and agent-writable, and the loader
        # preserves some of these values verbatim (e.g. kiro_agent), so a
        # non-string can arrive here. dict.get on an unhashable value raises
        # TypeError, and doctor must diagnose a malformed config, not crash
        # on it -- a non-string never names a deprecated spec, so skip it.
        if not isinstance(name, str) or not name or (skip_crews and name in crew_names):
            return
        replacement = DEPRECATED_AGENT_SPECS.get(name)
        if replacement:
            findings.append((holder, name, replacement))

    # Crew bindings: config.json agents.<name>.kiro_agent. A crew name is not
    # skipped here -- crew_names shields only the LEAF surfaces that resolve
    # through a crew, and a kiro_agent that happens to equal a crew name is
    # not resolved again. The shipped alias entry is skipped: Kiro Crew writes
    # it, so the user has nothing to rename (is_shipped_alias_entry).
    for crew_name, crew in cfg.agents.items():
        if is_shipped_alias_entry(crew_name, crew):
            continue
        name = crew.kiro_agent
        if not isinstance(name, str) or not name:
            continue
        replacement = DEPRECATED_AGENT_SPECS.get(name)
        if replacement:
            findings.append((f"crew {render._safe_display(crew_name)}", name, replacement))

    # The config's own persisted agent selectors.
    _add("agent.default_agent", cfg.agent.default_agent)
    # The agent every conductor-mode chat switches to. The deprecated name is a
    # conductor, so this is the selector most likely to still name it. It is
    # always a template name (a name that is only a crew's cannot run conductor
    # mode), so it is not shielded by crew_names.
    _add("agent.crew_mode_agent", cfg.agent.crew_mode_agent, skip_crews=False)
    _add("session.pool_agent", cfg.session.pool_agent)
    for channel_id, channel in cfg.slack_channels.items():
        _add(f"slack channel {render._safe_display(channel_id)}", channel.agent)

    # Cron jobs: the agent names dispatch actually runs, read off crons.json
    # (agent_id, or the agent_sequence entries when the sequence dispatches).
    for holder, name in job_agent_names_from_disk():
        _add(f"cron job {render._safe_display(holder)}", name)

    # Chat slots: each open tab's persisted agent from its transcript metadata.
    for slot_key, name in _open_slot_agent_names():
        _add(f"chat slot {render._safe_display(slot_key)}", name)

    if not findings:
        return

    print("\nDeprecated Agent Specs")
    for holder, name, replacement in findings:
        print(
            f"  {holder}:  \u26a0\ufe0f  names deprecated agent spec "
            f"'{name}' -- rename it to '{replacement}'"
        )
    print(
        "               A deprecated spec still resolves this release and is "
        "deleted next release; a config still naming it then fails with "
        "'Mode not found' at dispatch time."
    )
    issues.append("a config names a deprecated agent spec")


def _doctor_unreadable_allowed_commands(
    cfg: KiroCrewConfig, project_dir: str | None, issues: list[str]
) -> None:
    """Report each agent spec ``toolsSettings`` shell ``allowedCommands`` entry Kiro
    Crew cannot read.

    On KAS and claude Kiro Crew answers those entries at its own gate, and refuses
    what they do not match under ``denyByDefault``, reading each with
    ``platform/allowed_commands.py``. An entry outside that syntax allows nothing,
    so a command only it matches asks, or is refused, a scheduled job's included,
    and this row is where an operator learns which entry before a run does. Shown
    only when a selected role runs one of those two backends (a positive test):
    kiro-cli reads the entries itself. Scans the user-level specs and, as the
    model-pin audit does, the project's; a spec the hardened reader refuses is that
    audit's to report. Silent when every entry reads.
    """
    from kiro_crew.agent_sdk.kas_tool_view import unreadable_allowed_commands

    selected = (cfg.agent.acp_backend, cfg.agent.member_acp_backend)
    runs_claude = cli_doctor._selected_roles_run_claude(cfg)
    if cli_doctor.ACP_BACKEND_KAS not in selected and not runs_claude:
        return
    findings: list[tuple[str, str, str, str]] = []
    try:
        for agent, tools_settings in _spec_tools_settings(project_dir):
            for key, entry, reason in unreadable_allowed_commands(tools_settings):
                findings.append((agent, key, entry, reason))
    except Exception:  # noqa: BLE001 -- doctor must survive a broken spec tree
        cli_doctor.logger.debug("doctor: allowedCommands scan failed", exc_info=True)
        return
    if not findings:
        return
    # Each value comes from a spec's own text, so it is shown through _safe_display.
    for agent, key, entry, reason in findings:
        print(
            f"  allowed cmd: ⚠️  {render._safe_display(agent)} "
            f"toolsSettings.{key}.allowedCommands entry {render._safe_display(entry)}: {reason}"
        )
    render._print_wrapped(
        "Kiro Crew answers allowedCommands itself on KAS and claude and cannot read "
        "these entries, so each allows nothing: a command only it matches asks for "
        "approval, or is refused when denyByDefault is set, a scheduled job's "
        "included. Rewrite each in the syntax agent-spec-fields.md lists under "
        "toolsSettings."
    )
    issues.append("an agent spec has allowedCommands entries Kiro Crew cannot read")


def _doctor_rejected_hooks_dir(issues: list[str]) -> None:
    """Name an ``agent.kiro_hooks_dir`` Kiro Crew does not read hooks from, and why.

    Silent when the setting is unset or its folder is used.
    """
    from kiro_crew.kiro_hooks_dir_report import rejected_kiro_hooks_dir

    try:
        rejected = rejected_kiro_hooks_dir()
    except Exception:  # noqa: BLE001 -- doctor must survive a broken setup
        cli_doctor.logger.debug("doctor: hooks folder check failed", exc_info=True)
        return
    if rejected is None:
        return
    print(f"  hooks folder: ❌ {render._safe_display(rejected['path'])} is not used")
    render._print_wrapped(
        f"agent.kiro_hooks_dir in config.json is rejected: {rejected['reason']}. Hooks are "
        f"read from {rejected['read_from']} instead. Change the setting "
        "with kirocrew config edit.",
        keep=(rejected["reason"], rejected["read_from"]),
    )
    issues.append("agent.kiro_hooks_dir is not used")


def _doctor_unusable_settings(issues: list[str]) -> None:
    """Name each settings file that keeps agent specs from being rebuilt, and its fix.

    Silent when ``config.json`` and ``agent.json`` are usable or absent.
    """
    from kiro_crew.unusable_agent_settings import unusable_settings_files

    try:
        problems = unusable_settings_files()
    except Exception:  # noqa: BLE001 -- doctor must survive a broken setup
        cli_doctor.logger.debug("doctor: agent settings check failed", exc_info=True)
        return
    for problem in problems:
        print("  settings:    ❌ some agents keep their last settings")
        render._print_wrapped(
            f"{problem}. Then restart Kiro Crew, or run kirocrew setup --agent-only.",
            keep=(problem.path,),
        )
        issues.append("a settings file agents are built from cannot be used")


def _spec_tools_settings(project_dir: str | None) -> Iterator[tuple[str, Any]]:
    """Each agent spec's name and ``toolsSettings``: the user-level specs, then the project's.

    The project tree is skipped when it is a sensitive path. A spec the hardened
    reader refuses is left out: the model-pin audit reports it. Raises on a tree
    it cannot walk, so each caller decides how its row survives that.
    """
    directories = [cli_doctor._agents_dir()]
    if project_dir and not cli_doctor.is_sensitive_path(str(project_dir)):
        directories.append(cli_doctor.project_agents_dir(project_dir))
    for directory in directories:
        for path in cli_doctor._strict_agent_json_specs(directory):
            data = cli_doctor._read_agent_spec(path, operation="doctor", source="cli")
            if not isinstance(data, dict):
                continue
            name = data.get("name")
            yield (name if isinstance(name, str) and name else path.stem), data.get("toolsSettings")


def _doctor_codex_unenforced_allowlists(
    cfg: KiroCrewConfig, project_dir: str | None, issues: list[str]
) -> None:
    """Name each agent spec whose shell or write allowlist a Codex session does not apply.

    A spec's shell ``denyByDefault`` and write ``fallbackAction: "deny"`` are
    enforced by kiro-cli itself, and by Kiro Crew's gate on the backends in
    ``ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS``. Codex is in neither: no
    codex-acp mode makes every shell command and edit ask Kiro Crew, so the gate
    never sees them and neither allowlist restricts anything. A new chat already
    says so in its session-start notice; scheduled jobs and crewmate workers get
    no notice, so this row is where an operator learns it. Shown only when a
    selected role runs Codex (a positive test), and silent once Codex joins that
    set. Scans the specs ``_doctor_unreadable_allowed_commands`` scans.
    """
    from kiro_crew.agent_sdk.backends import (
        ACP_BACKEND_CODEX,
        ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS,
    )
    from kiro_crew.agent_sdk.tools_settings_reach import deny_by_default_allowlists

    if ACP_BACKEND_CODEX in ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS:
        return
    if not cli_doctor._selected_roles_run_codex(cfg):
        return
    findings: list[tuple[str, str]] = []
    try:
        for agent, tools_settings in _spec_tools_settings(project_dir):
            allowlists = deny_by_default_allowlists(tools_settings)
            if allowlists:
                findings.append((agent, " and ".join(allowlists)))
    except Exception:  # noqa: BLE001 -- doctor must survive a broken spec tree
        cli_doctor.logger.debug("doctor: codex allowlist scan failed", exc_info=True)
        return
    if not findings:
        return
    # The agent name comes from a spec's own text, so it is shown through _safe_display.
    for agent, lists in findings:
        print(
            f"  allowlists:  ⚠  {render._safe_display(agent)} sets a {lists} allowlist "
            "that Codex sessions do not apply"
        )
    render._print_wrapped(
        "On the Codex backend neither Codex nor Kiro Crew applies an agent spec's "
        "toolsSettings shell or write allowlist: Codex's own mode and Kiro Crew's "
        "approval settings decide what runs, and nothing refuses a command or write "
        "because the allowlist leaves it out. Run an agent that relies on one on "
        "kiro-cli, KAS, claude or opencode."
    )
    issues.append("an agent spec sets an allowlist that Codex sessions do not apply")


def _doctor_claude_backend(issues: list[str], *, required: bool) -> None:
    """Report the Claude Code agent backend, installed or not.

    Its own function, not an inline block, so a test can exercise the reporting
    without running the whole doctor -- the full ``_doctor()`` shells out to
    ``kiro-cli whoami`` and probes the host, and a test must not reach an
    operator's real installation to check three print statements.

    Claude Code needs TWO binaries and the probe names whichever is absent, so a
    half-install does not read as a total one. *required* is True when a selected
    role (``agent.acp_backend`` or ``agent.member_acp_backend``) runs this harness:
    a missing component is then an issue, because every session on that role fails
    to spawn. Otherwise it is an optional backend and kiro-cli is the floor, so
    absence is informational. ``UNKNOWN`` or a raising probe is never an issue
    either way: a check that could not answer is no evidence of absence. The verdict comes from
    ``agent_sdk.probe_backend`` -- the same owner ``GET /api/acp-backends`` uses --
    so doctor and the dashboard cannot give different answers.
    """
    try:
        from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE
        from kiro_crew.agent_sdk import INSTALLED, MISSING, probe_backend

        claude_state = probe_backend(ACP_BACKEND_CLAUDE)
    except Exception:
        claude_state = None
    if claude_state is None:
        print("  claude-acp:  ⚠️  could not check")
    elif claude_state.installed == INSTALLED:
        # The probe resolves the adapter through the spawn's own resolver, which honours
        # CLAUDE_AGENT_ACP_BIN, a vendored node_modules and a mise shim -- none of which
        # a plain PATH lookup sees. So `which` is best-effort here and its miss must not
        # print as a location: naming the path only when we actually have one beats
        # printing "✅ None" for a working install.
        #
        # Says "installed", NOT "selectable": this branch reads the INSTALL probe, and
        # whether the deployment may select the backend is a separate answer that
        # ``apply_selectable_denials`` can say no to. Calling an install "selectable"
        # would print the opposite of the truth on a policy-denied deployment.
        version = _claude_adapter_version()
        shown = f" {version}" if version else ""
        where = shutil.which(_CLAUDE_ACP_BIN)
        if where:
            print(f"  claude-acp:  ✅ {where}{shown} (Claude Code installed)")
        else:
            print(f"  claude-acp:  ✅ resolved off PATH{shown} (Claude Code installed)")
        _warn_old_claude_adapter(version)
    elif claude_state.installed == MISSING:
        missing = ", ".join(claude_state.missing_components) or "components"
        if required:
            print(f"  claude-acp:  ❌ {missing} not found (a selected backend runs it)")
            issues.append(f"claude-acp: {missing} not found")
        else:
            print(f"  claude-acp:  ⏭  {missing} not found (optional agent backend)")
        if claude_state.install_command:
            print(f"               {claude_state.install_command}")
    else:
        # UNKNOWN: the check itself failed. Reporting that as "not found" would send
        # someone to install what they may already have -- the exact collapse the
        # probe's three-valued verdict exists to prevent, and which the dashboard
        # also refuses to make.
        print("  claude-acp:  ⚠️  could not check")


def _claude_adapter_version() -> str:
    """The installed adapter's npm package version, or ``""`` when unreadable.

    Never ``claude-agent-acp --version``: old releases ignore the flag and wait on
    stdin, which would hang doctor.
    """
    try:
        from kiro_crew.agent_sdk.drivers.acp import claude_adapter_disk_version

        return claude_adapter_disk_version()
    except Exception:
        return ""


def _warn_old_claude_adapter(version: str) -> None:
    """A warning row when *version* is below the floor; never an issue.

    Below the floor sessions still start (Crew withholds what that adapter cannot
    honour), so this informs rather than fails doctor.
    """
    try:
        from kiro_crew.agent_sdk.drivers.acp import (
            claude_adapter_install_command,
            claude_adapter_min_version,
            claude_adapter_version_is_below_floor,
        )

        if not claude_adapter_version_is_below_floor(version):
            return
        floor = claude_adapter_min_version()
        command = claude_adapter_install_command()
    except Exception:
        return
    print(f"               ⚠️  claude-agent-acp {version} is older than {floor}; update it:")
    print(f"               {command}")


def _doctor_codex_backend(issues: list[str], *, required: bool) -> None:
    """Report the Codex agent backend, installed or not.

    The rules of ``_doctor_claude_backend``, for the one component Codex needs: the
    codex-acp adapter. *required* is True when a selected role runs Codex, and a
    ``MISSING`` verdict is then an issue, because every session on that role fails
    to spawn. ``UNKNOWN`` or a raising probe is never an issue. The verdict comes
    from ``agent_sdk.probe_backend``, which the dashboard also reads.
    """
    try:
        from kiro_crew.agent_sdk import INSTALLED, MISSING, probe_backend
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX

        codex_state = probe_backend(ACP_BACKEND_CODEX)
    except Exception:
        codex_state = None
    if codex_state is None:
        print("  codex-acp:   ⚠️  could not check")
    elif codex_state.installed == INSTALLED:
        # The path and the version come from the resolver the spawn uses, never
        # from ``which``: CODEX_ACP_BIN, a vendored node_modules or a mise shim can
        # win over the copy on PATH, and the row must name the adapter that runs.
        where, version = _codex_adapter_install()
        shown = f" {version}" if version else ""
        print(f"  codex-acp:   ✅ {where or 'path not read'}{shown} (Codex installed)")
        _warn_untested_codex_adapter(version)
    elif codex_state.installed == MISSING:
        missing = ", ".join(codex_state.missing_components) or "components"
        if required:
            print(f"  codex-acp:   ❌ {missing} not found (a selected backend runs it)")
            issues.append(f"codex-acp: {missing} not found")
        else:
            print(f"  codex-acp:   ⏭  {missing} not found (optional agent backend)")
        if codex_state.install_command:
            print(f"               {codex_state.install_command}")
    else:
        print("  codex-acp:   ⚠️  could not check")


def _codex_adapter_install() -> tuple[str, str]:
    """The resolved codex-acp entry and its npm package version, ``""`` when unread.

    Never by running the adapter: codex-acp serves stdin on any argv, so a
    ``--version`` probe would hang doctor.
    """
    try:
        from kiro_crew.agent_sdk.drivers.acp import codex_adapter_disk_install

        return codex_adapter_disk_install()
    except Exception:
        return "", ""


def _warn_untested_codex_adapter(version: str) -> None:
    """A warning row when *version* is outside the tested range; never an issue.

    Sessions still start on such a release, and each new chat shows the same
    notice, so this row informs rather than fails doctor.
    """
    try:
        from kiro_crew.agent_sdk.drivers.acp import codex_adapter_untested_version_notice

        notice = codex_adapter_untested_version_notice(version)
    except Exception:
        return
    if notice:
        print(f"               ⚠️  {notice}")


def _backend_policy_label(backend: str) -> str:
    """The human spelling of *backend*, matching the refs row's own labels.

    ``ACP_BACKEND_KIRO`` is the empty string, so a bare id renders as nothing;
    the policy mapping is the one place that already owns a printable name for
    every id this build can spell.
    """
    from kiro_crew.acp_backends import POLICY_ID_BY_BACKEND

    return POLICY_ID_BY_BACKEND.get(backend, backend) or backend


def _doctor_agent_auth() -> None:
    """One sign-in row per selectable harness, projected from its declaration.

    Every row comes from ``agent_sdk.host_auth``, the same declaration the
    credential floor and ``GET /api/acp-backends`` read, so doctor cannot say
    something the panel contradicts. The loop covers every selectable harness and
    reads each one's remedy, signed-out message and store label from its
    declaration, so a harness that becomes selectable gets a row with no edit
    here, and a signed-out one cannot read as ready by being left out.

    Iterates ``acp_backends.selectable_backend_values()`` -- the sorted form of
    ``selectable_backends()``, which is already this module's neighbourhood via
    ``_doctor_claude_backend``'s local ``acp_backends`` import. Chosen over
    ``agent_sdk.probe_backends()`` for two reasons: it is the set the operator can
    actually select (a policy-denied harness needs no sign-in advice), and it
    answers without spawning the install probes' subprocesses, which this row does
    not need.

    **This checks only credentials that are the host's own, and deliberately.**
    Two stores qualify: the HOST identity store, probed through ``kiro-cli
    whoami`` (kiro-cli signs in to it, so its state is the host's own and
    readable here), and Crew's own sign-in vault, which a harness in
    ``ACP_BACKENDS_HOST_AUTH_CALLBACK`` draws on whenever the vault holds a
    usable identity -- the same runtime decision the KAS relay makes at spawn,
    so the row reports the store the next spawn will actually use. Every other
    harness keeps its entitlement in a file it owns, and reading that file is
    exactly what the credential floor exists to forbid -- a probe here would be
    the one reader the floor cannot fence. So those rows name the store and
    print the declared remedy unprobed: advice that is always correct beats a
    verdict obtained by breaking the floor.

    Advisory only, which is why it takes no ``issues`` list: a harness the operator
    has not signed into is not a broken installation, and failing doctor's exit code
    on it would make the default host red for an optional backend.
    """
    from kiro_crew.acp_backends import POLICY_ID_BY_BACKEND, selectable_backend_values
    from kiro_crew.agent_sdk import (
        entitlement_label,
        kas_bundle,
        signs_in_separately,
    )
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_HOST_AUTH_CALLBACK
    from kiro_crew.agent_sdk.host_auth import (
        for_terminal,
        pod_kas_login_command,
        sign_in_remedy,
        signed_out_message,
    )
    from kiro_crew.crewmate_harness import kiro_cli_outside_installation
    from kiro_crew.kiro_cli_bundle import spawn_login_command

    # A pod's sign-in command, kept on one line by the wrapping printer below.
    pod_login = (pod_kas_login_command(os.environ),)

    # Read through the facade, as every family does: a second binding here would
    # be one a patch of ``cli_doctor.ACP_BACKEND_KAS`` does not reach.
    kas_backend = cli_doctor.ACP_BACKEND_KAS

    try:
        backends = selectable_backend_values()
    except Exception:
        # Reading the registry must not break triage; the rows are advisory.
        return

    # KAS runs Crew's own engine whichever role selects it, and the vault is its
    # ONLY owner (acp-client.md, "KAS bundle route"), so its row never falls
    # through to the kiro-cli store: on a Claude main beside KAS crewmates, as on
    # a KAS main, that store is one no KAS spawn reads.
    # Nothing here runs kiro-cli: its sign-in is no row's answer, so it is not asked.
    kiro_cli_unused = kiro_cli_outside_installation()

    # Probed at most once even though two harnesses share the host store: kiro and
    # KAS both resolve tokens from it, and spawning ``whoami`` per row would pay
    # twice for one answer.
    host_signed_in: bool | None = None
    host_probed = False
    # The vault too is probed at most once, for the same reason: every
    # host-auth-callback harness draws on the one vault.
    vault_owns = False
    vault_detail: str | None = None
    vault_hidden: str | None = None
    vault_probed = False
    key_signs_in = False

    for backend in backends:
        try:
            remedy = sign_in_remedy(backend)
            signed_out = signed_out_message(backend)
            separate = signs_in_separately(backend)
        except Exception:
            continue
        label = f"{POLICY_ID_BY_BACKEND.get(backend, backend) or backend} auth:"
        # The LABEL, not the identifier. ``entitlement_source`` is code
        # (``own_credential_file``), and printing it put snake_case internals in a
        # row an operator is meant to read during triage.
        source = entitlement_label(backend)

        if separate:
            # No probe, by the rule above. "not checked here" is load-bearing: it
            # tells the operator this ➖ is an absence of evidence, not a verdict
            # that the harness is signed out.
            print(f"  {label.ljust(13)}➖ {source} (not checked here)")
            # The ACTION, not the state: nothing was measured on this row, and a
            # line reading "is not signed in" under a "not checked here" would
            # contradict the line above it and train the reader to skip both.
            render._print_wrapped(remedy)
            continue

        if backend in ACP_BACKENDS_HOST_AUTH_CALLBACK:
            # The spawn picks this harness's auth owner at runtime -- Crew's vault
            # when it holds a usable identity, kiro-cli's store otherwise (see
            # ``kas_host_auth``) -- so the row mirrors that decision instead of the
            # declaration's compile-time constant, which cannot.
            if not vault_probed:
                vault_probed = True
                try:
                    # Deferred import, same seam as ``_report_kas_backend``:
                    # ``kiro_crew.auth`` brings the cryptography wheel with it, so it
                    # loads only when this row asks. An import or probe failure
                    # degrades to the kiro-cli branch below rather than losing the
                    # row.
                    from kiro_crew.auth.bridge import (
                        api_key_sign_in_applies,
                        describe_vault_identity,
                        vault_holds_identity,
                    )

                    vault_owns = vault_holds_identity()
                    vault_detail = describe_vault_identity()
                    key_signs_in = api_key_sign_in_applies(os.environ)
                except Exception:
                    vault_owns = False
                    vault_detail = None
                    key_signs_in = False
                if vault_owns and not (vault_detail or "").endswith("-> usable"):
                    vault_hidden = confinement._crew_vault_hidden()
            if backend == kas_backend and key_signs_in:
                # agent.kas_api_key_sign_in: the engine signs in with the key itself,
                # ahead of a stored sign-in when agent.kas_api_key_first puts it first.
                print(f"  {label.ljust(13)}✅ KIRO_API_KEY (agent.kas_api_key_sign_in)")
                continue
            if vault_owns and vault_hidden:
                # The sandbox hides the vault from this shell, so its verdict and
                # remedy would be about the sandbox, not the sign-in.
                render._print_confined_skip(label.rstrip(":"), vault_hidden)
                continue
            if vault_owns:
                # Ownership and health are separate facts: the vault still owns the
                # next spawn when the issuer has REJECTED its refresh token, because
                # ``is_usable`` cannot know that without a network call (see its
                # docstring) and ``vault_holds_identity`` reads only it. The glyph
                # column is what an operator scans, so ✅ requires a verdict that
                # affirms it: a detail line ending "-> usable". A missing detail
                # (the two reads disagree -- a logout landed between them, or the
                # describe probe failed) and an unrecognized verdict both degrade
                # to ⚠️, never to a false ✅.
                healthy = vault_detail is not None and vault_detail.endswith("-> usable")
                glyph = "✅ " if healthy else "⚠️  "
                print(f"  {label.ljust(13)}{glyph}Kiro Crew vault (signed in through Kiro Crew)")
                if vault_detail:
                    render._print_wrapped(f"crew vault: {vault_detail}")
                if backend == kas_backend:
                    # No second store to mention: the bundle has no kiro-cli owner.
                    continue
                if host_signed_in is True:
                    # Both stores hold a sign-in, and they can be DIFFERENT
                    # accounts (the usage reader's identity checks exist for
                    # exactly that). Reported, not adjudicated: the relay uses the
                    # vault, and which account is "right" is not this row's
                    # question.
                    render._print_wrapped(
                        f"{source} is also present and may be a different account "
                        "(the kiro-cli row reports it); the relay uses the vault."
                    )
                continue
            if backend == kas_backend:
                # Nothing usable in the vault and no fallback owner: the engine's
                # first prompt will fail with its own "not signed in". The remedy
                # names Crew's sign-in alone, never ``kiro-cli login``.
                print(f"  {label.ljust(13)}⏹ Kiro Crew vault; not signed in")
                render._print_wrapped(
                    for_terminal(kas_bundle.KAS_BUNDLE_SIGN_IN_REMEDY), keep=pod_login
                )
                if vault_detail:
                    render._print_wrapped(f"crew vault: {vault_detail}")
                continue
            # Nothing usable in the vault: the kiro-cli branch below is the
            # runtime's fallback owner, so it is this row's report too. A stored
            # identity the probe rejected is still printed beneath the row --
            # that entry is exactly why a spawn is failing when the operator has
            # signed in through Crew and the sign-in has since lapsed.

        if kiro_cli_unused:
            state = (
                "not checked (no selected harness runs kiro-cli)"
                if cli_doctor.kiro_cli_installed()
                else "kiro-cli not installed"
            )
            print(f"  {label.ljust(13)}⏭  {source}; {state}")
            continue
        if not host_probed:
            host_signed_in = cli_doctor._kiro_cli_signed_in()
            host_probed = True
        if backend == kas_backend:
            # KAS on the relay with an empty vault: kiro-cli's store answers this
            # spawn. The row names that route, and its remedy is the Kiro sign-in,
            # which the next spawn uses (through kiro-cli, or on Kiro Crew's own
            # engine when kiro-cli cannot run).
            if host_signed_in is True:
                print(f"  {label.ljust(13)}✅ {source} (KAS through kiro-cli's relay)")
            else:
                state = "could not check" if host_signed_in is None else "not signed in"
                glyph = "⚠  " if host_signed_in is None else "⏹ "
                print(f"  {label.ljust(13)}{glyph}{source}; {state} (KAS through kiro-cli's relay)")
                render._print_wrapped(for_terminal(remedy), keep=pod_login)
            if vault_detail:
                render._print_wrapped(f"crew vault: {vault_detail}")
            continue
        if host_signed_in is True:
            print(f"  {label.ljust(13)}✅ {source}")
        elif host_signed_in is None and not cli_doctor.resolve_kiro_cli():
            # Nothing to ask, so not a failed check: the kiro-cli row above
            # already reports the missing install.
            print(f"  {label.ljust(13)}⏭  {source}; kiro-cli not installed")
        elif host_signed_in is None:
            print(f"  {label.ljust(13)}⚠️  {source}; could not check")
        else:
            print(f"  {label.ljust(13)}⏹ {source}; not signed in")
            # The signed-out STATEMENT here, because this row alone has evidence:
            # the host identity store is the one store this core may read.
            # Wrapped, not reflowed: ``textwrap.wrap`` only inserts line breaks, so
            # the operator reads the declared wording, which is what the panel shows.
            # The sign-in command stays on one line: a bundled copy's path has spaces.
            render._print_wrapped(signed_out, keep=(spawn_login_command(),))
        if backend in ACP_BACKENDS_HOST_AUTH_CALLBACK and vault_detail:
            render._print_wrapped(f"crew vault: {vault_detail}")
