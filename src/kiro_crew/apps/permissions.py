"""App permissions — validate and enforce declared permissions.

Apps declare permissions in their manifest. KiroCrew validates them at
install time and enforces them at runtime.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from kiro_crew.apps import harness_requirements, host_data_grants
from kiro_crew.apps.manager import _read_installed, get_app_manifest, is_app_enabled
from kiro_crew.apps.manifest import AppManifest

logger = logging.getLogger(__name__)


@dataclass
class PermissionCheck:
    """Result of a permission validation check."""

    allowed: bool = True
    warnings: list[str] = field(default_factory=list)
    denied: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"allowed": self.allowed}
        if self.warnings:
            d["warnings"] = self.warnings
        if self.denied:
            d["denied"] = self.denied
        return d


def validate_permissions(manifest: AppManifest) -> PermissionCheck:
    """Validate an app's declared permissions.

    Returns a PermissionCheck with warnings for broad permissions
    and denied items for unsafe requests.
    """
    result = PermissionCheck()
    perms = manifest.permissions

    # Check for broad MCP tool access
    if len(perms.mcpTools) > 10:
        result.warnings.append(
            f"App requests access to {len(perms.mcpTools)} MCP tools — review carefully"
        )

    # Network access warning
    if perms.network:
        result.warnings.append("App requests network access — it can make outbound HTTP calls")

    # Shared memory warning
    if perms.memory == "shared":
        result.warnings.append(
            "App requests shared memory access — it can read/write KiroCrew's memory stores"
        )

    # Path traversal in any resource paths
    for path_list_name in ("agents", "skills", "sops"):
        for p in getattr(manifest, path_list_name, []):
            if ".." in str(p):
                result.denied.append(f"path traversal in {path_list_name}: {p}")
                result.allowed = False

    return result


def check_tool_permission(app_name: str, tool_name: str, manifest: AppManifest) -> bool:
    """Check if an app is allowed to use a specific MCP tool.

    Returns True if the tool is in the app's declared mcpTools list,
    or if the app declares no tool restrictions (empty list = unrestricted).
    A host tool declared in ref form (``@kirocrew-core/memory_recall``) counts
    as its bare name; see :func:`_declared_tool_names`.
    """
    if not manifest.permissions.mcpTools:
        return True  # no restrictions declared
    return tool_name in _declared_tool_names(manifest)


def _declared_tool_names(manifest: AppManifest) -> set[str]:
    """``permissions.mcpTools`` with each managed-server ref cut to its bare tool name.

    Agent ``tools`` lists name a host tool as ``@<server>/<tool>``, so an author may
    write that form here too. Managed tools are judged by bare name, so a ref whose
    ``<server>`` is a host-managed server counts as ``<tool>``. Any other entry, an
    app's own ``@<app>/...`` or ``@<app>:...`` tool included, is kept as written.
    """
    from kiro_crew.mcp_discovery import _MANAGED_SERVER_TOOL_MODULES

    names: set[str] = set()
    for entry in manifest.permissions.mcpTools:
        if entry.startswith("@"):
            server, sep, tool = entry[1:].partition("/")
            if sep and tool and server in _MANAGED_SERVER_TOOL_MODULES:
                names.add(tool)
                continue
        names.add(entry)
    return names


#: Managed tools the framework wires into every app agent's own view, so a
#: declared ``mcpTools`` list never derives them into the exclusion.
_FRAMEWORK_REQUIRED_MANAGED_TOOLS: frozenset[str] = frozenset({"skill_search"})


class ManagedToolExclusion(NamedTuple):
    """What an app agent's spec withholds from it, per :func:`managed_tool_exclusion`.

    ``tools`` are bare managed tool names for ``managedToolPolicy.exclude``;
    ``servers`` are whole managed servers for ``managedToolPolicy.excludeServers``.
    """

    tools: list[str]
    servers: list[str]


def managed_tools_to_exclude(manifest: AppManifest) -> list[str]:
    """The managed tool names :func:`managed_tool_exclusion` withholds (``tools`` only)."""
    return managed_tool_exclusion(manifest).tools


def managed_tool_exclusion(manifest: AppManifest) -> ManagedToolExclusion:
    """Host-managed tools and servers an app agent may NOT reach, given its ``mcpTools``.

    ``permissions.mcpTools`` is the app author's allow-list of the tools the app's
    own agent and cron sessions use. The gateway mounts its OWN managed MCP servers
    (``kirocrew-core`` / ``kirocrew-cron`` / ``kirocrew-dashboard`` / … -- every name
    in ``mcp_discovery._MANAGED_SERVER_TOOL_MODULES``) into every agent regardless of
    that agent's config, so an app that declared a NARROW list still had the full
    managed surface at runtime -- the allow-list scoped nothing. This turns the
    declaration into a deny-list the framework can enforce through the mechanism that
    already gates managed tools per agent (``managedToolPolicy``, read per session by
    the managed servers): every managed tool the app did NOT declare.

    Returns an empty exclusion -- no restriction -- when ``mcpTools`` is empty (an app
    that declares nothing stays unrestricted, matching :func:`check_tool_permission`).
    Otherwise ``tools`` is the sorted managed tools that fail that same predicate.
    Only host-managed tool names are considered: an app's own server tools
    (``@<app>:...``) and an agent's base built-ins (``read`` / ``glob`` / ``grep``) are
    never in the managed universe, so this never strips the tools the app ships or
    needs to read files -- it withholds only the host capabilities the author did not
    ask for.

    The universe is the AUTHORITATIVE managed-tool set -- each managed server's own
    tool declaration read in-process -- not the display-title table, which tables
    only three of the ten managed servers.

    FAIL-CLOSED on an unreadable server: when a managed server's tool declaration
    cannot be read, its tool names are unknown, so no name-based exclusion can cover
    them. That server is returned in ``servers`` instead, and the agent's spec
    withholds it WHOLE (``managedToolPolicy.excludeServers``) -- every one of its
    tools, a declared one included -- until a later materialization reads it. The
    agent loses that server rather than gaining every tool on it.

    Managed tools the FRAMEWORK itself relies on for every app agent are never
    derived into ``tools`` (:data:`_FRAMEWORK_REQUIRED_MANAGED_TOOLS`): an app
    agent's skills are served through ``skill_search``, so excluding it would cut
    the agent off from its own mapped skills. An author can still exclude one of
    these explicitly in the agent spec. A withheld server is withheld whole, these
    included: the framework cannot tell which tools that server would have served.
    """
    if not manifest.permissions.mcpTools:
        return ManagedToolExclusion([], [])
    app_name = manifest.name
    universe, unreadable = _read_managed_tool_universe()
    tools = sorted(
        tool
        for tool in universe - _FRAMEWORK_REQUIRED_MANAGED_TOOLS
        if not check_tool_permission(app_name, tool, manifest)
    )
    return ManagedToolExclusion(tools, sorted(unreadable))


def _managed_tool_universe() -> set[str]:
    """Every tool name the READABLE host-managed MCP servers expose.

    See :func:`_read_managed_tool_universe`, which also names the servers that
    could not be read.
    """
    return _read_managed_tool_universe()[0]


def _read_managed_tool_universe() -> tuple[set[str], list[str]]:
    """``(tool names, unreadable servers)`` over Kiro Crew's own managed MCP servers.

    The union of each managed server's declared tools, read in-process from the
    server module's own declaration (via
    ``mcp_discovery_managed.managed_tool_names_for_policy``) -- the SAME names a
    spawned ``tools/list`` would return, over every server in
    ``_MANAGED_SERVER_TOOL_MODULES``. A pure, cheap read: no subprocess.

    UNCONDITIONAL on purpose, unlike discovery's "what is live now" read: a server
    that HIDES its tools behind a runtime enable must still contribute its tools
    here, or the deny-list would omit them and enabling the feature later -- which
    does not re-materialize this app agent -- would let a scoped app call tools it
    never declared. The policy reader returns the full ``_tool_definitions()`` for
    such a server.

    A server whose declaration cannot be read (``None``) contributes no names and
    is returned in the second element, so the caller withholds it whole rather
    than leaving its tools reachable; it is logged at warning. The import is
    deferred because ``permissions`` is loaded early in the apps boot path.
    """
    from kiro_crew.mcp_discovery import _MANAGED_SERVER_TOOL_MODULES
    from kiro_crew.mcp_discovery_managed import managed_tool_names_for_policy

    universe: set[str] = set()
    unreadable: list[str] = []
    for server in _MANAGED_SERVER_TOOL_MODULES:
        tools = managed_tool_names_for_policy(server)
        if tools is None:
            logger.warning(
                "mcpTools enforcement: could not read managed tools for %s in-process; "
                "withholding the whole server from scoped app agents until a later "
                "materialization reads it",
                server,
            )
            unreadable.append(server)
            continue
        universe.update(tools)
    return universe, unreadable


class SessionControlGrant(NamedTuple):
    """An app's user-session control grant and its member-thread scope, judged together.

    ``granted`` is :func:`app_can_manage_session_approvals`. ``member_threads``
    is held only when ``granted`` is, and only when the manifest that grant was
    judged against declares ``permissions.memberThreads``: the scope is a
    property of that one manifest, never of a later read.
    """

    granted: bool
    member_threads: bool


NO_SESSION_CONTROL = SessionControlGrant(granted=False, member_threads=False)


#: Why an app does not hold the user-session control grant, as
#: :func:`session_approval_denial_cause` names it.
SESSION_APPROVAL_NOT_DECLARED = "not_declared"
SESSION_APPROVAL_CONSENT_PENDING = "consent_pending"
SESSION_APPROVAL_DISABLED = "disabled"
SESSION_APPROVAL_UNAVAILABLE = "unavailable"


def session_approval_denial_cause(app_name: str, *, manifest: AppManifest | None = None) -> str:
    """Why *app_name* does not hold the user-session control grant, ``""`` when it does.

    The one decision behind :func:`app_can_manage_session_approvals`. The cause
    names who can clear it: ``not_declared`` (the manifest lacks
    ``permissions.sessionApproval``), ``consent_pending`` (declared, but the owner
    has not allowed it), ``disabled`` (the app is off), ``unavailable`` (nothing
    could be read, or the state moved between reads).

    Read the live manifest on every decision. App tokens can outlive an enable
    cycle, so a cached grant must not survive a disable or manifest edit.

    *manifest* is the live manifest the caller already read, as
    ``_read_installed`` takes it: :func:`app_session_control_grant` passes the
    one it derives the member-thread scope from, so grant, consent, enabled
    state and scope are all judged against a single read. Left out, it is read
    here.

    Manifest FIRST, then ``enabled``. ``installed.json`` lives inside the app
    directory and is retired together with the old tree, so while an update
    swaps trees there is no metadata at all and ``enabled`` reads False; reading
    it last means whichever manifest was seen, the enabled state that follows is
    at least as new and cannot pair a widened grant with the pre-update state.
    """
    if not app_name:
        return SESSION_APPROVAL_UNAVAILABLE
    try:
        if manifest is None:
            manifest = get_app_manifest(app_name)
        if manifest is None:
            return SESSION_APPROVAL_UNAVAILABLE
        if not manifest.permissions.sessionApproval:
            return SESSION_APPROVAL_NOT_DECLARED
        # One record read, judged against the manifest read above, decides
        # consent and enablement together. A grant still waiting for its
        # consent moment is not held: a record written before the consent
        # marker existed reads as pending (``_session_approval_consent_unrecorded``).
        # An unreadable record is not evidence of consent either. The later
        # enablement read can only refuse, never grant.
        meta = _read_installed(app_name, manifest=manifest)
        if meta is None:
            return SESSION_APPROVAL_UNAVAILABLE
        if meta.sessionApprovalConsentPending:
            return SESSION_APPROVAL_CONSENT_PENDING
        if not meta.enabled:
            return SESSION_APPROVAL_DISABLED
        # The record said enabled and this read says not: the state moved under
        # the two reads, so name no cause a retry would not confirm.
        return "" if is_app_enabled(app_name) else SESSION_APPROVAL_UNAVAILABLE
    except Exception:
        logger.warning(
            "Could not resolve user-session control permission for app %s",
            app_name,
            exc_info=True,
        )
        return SESSION_APPROVAL_UNAVAILABLE


#: The ``chatSlots`` grant is not in the app's live manifest.
CHAT_SLOTS_NOT_DECLARED = "chat_slots_not_declared"


def chat_slots_denial_cause(app_name: str) -> str:
    """Why *app_name* may not run goal loops on its own chat slots, ``""`` when it may.

    Read live on every call, manifest first and then the installed record, in the
    order :func:`session_approval_denial_cause` uses, so a disable or a manifest
    edit takes effect on the next request.
    """
    if not app_name:
        return SESSION_APPROVAL_UNAVAILABLE
    try:
        manifest = get_app_manifest(app_name)
        if manifest is None:
            return SESSION_APPROVAL_UNAVAILABLE
        if not manifest.permissions.chatSlots:
            return CHAT_SLOTS_NOT_DECLARED
        meta = _read_installed(app_name, manifest=manifest)
        if meta is None:
            return SESSION_APPROVAL_UNAVAILABLE
        if not meta.enabled:
            return SESSION_APPROVAL_DISABLED
        return "" if is_app_enabled(app_name) else SESSION_APPROVAL_UNAVAILABLE
    except Exception:
        logger.warning("Could not resolve the chatSlots grant for app %s", app_name, exc_info=True)
        return SESSION_APPROVAL_UNAVAILABLE


def app_can_manage_session_approvals(app_name: str, *, manifest: AppManifest | None = None) -> bool:
    """Return whether an enabled app holds the user-session control grant.

    Granted only when :func:`session_approval_denial_cause` names no cause.
    *manifest* is passed through to it unchanged.
    """
    return session_approval_denial_cause(app_name, manifest=manifest) == ""


def app_session_control_grant(app_name: str) -> SessionControlGrant:
    """The app's user-session control grant and its member-thread scope, from ONE read.

    ``permissions.memberThreads`` is a SCOPE of the grant: it reaches nothing
    without it, and the consent the grant carries covers it only when the record
    says so. An enable records ``memberThreadsConsented`` while the manifest
    declares the scope, a manifest that newly declares it re-opens that consent
    (``manager_records._session_control_widening``), and a consented record
    without the marker (one written by a host that ignored the scope) reads
    pending (``manager_records._session_approval_consent_unrecorded``), so the
    grant is refused outright rather than held without its scope's consent.
    So the scope belongs to the
    manifest the grant was judged against, and it is taken from that read and no
    other: the manifest is read once here, :func:`app_can_manage_session_approvals`
    judges consent and enablement against it, and the scope is its flag. Read as
    two separate manifest reads, a request overlapping a manifest update could
    pair the consented, enabled record of the old manifest with the scope the
    new one declares and reach a member thread before the owner re-consented.
    Read live, like the grant, so removing the flag revokes the reach at once.
    Any read fault refuses both; a manifest absent here carries no scope, so if
    the judge's own read then finds one, it can only grant without the scope.
    """
    if not app_name:
        return NO_SESSION_CONTROL
    try:
        manifest = get_app_manifest(app_name)
    except Exception:
        logger.warning(
            "Could not resolve user-session control permission for app %s",
            app_name,
            exc_info=True,
        )
        return NO_SESSION_CONTROL
    if not app_can_manage_session_approvals(app_name, manifest=manifest):
        return NO_SESSION_CONTROL
    return SessionControlGrant(
        granted=True,
        member_threads=bool(manifest and manifest.permissions.memberThreads),
    )


#: How the install summary words each ``permissions.desktopCapabilities`` entry.
_DESKTOP_CAPABILITY_WORDS = {
    "screenCapture": "capture your screen",
    "localFiles": "show and open your local files",
    "gatewayChoice": "switch among your gateways",
}

#: How the install summary words each ``permissions.browser`` verb. An install
#: approves none of them: the owner approves each on the app's page.
#: ``permissions.hostData`` entry -> what the install summary says the gateway does.
_HOST_DATA_WORDS: dict[str, str] = {
    host_data_grants.AWS_PROFILES_READ: (
        "reads your registered AWS profiles (names, regions and account ids, never keys)"
        " and the profile names in your AWS config files"
    ),
    host_data_grants.AWS_PROFILES_EDIT: "adds and removes registered AWS profiles (not ~/.aws)",
    host_data_grants.ARTIFACTS_READ: (
        "reads every artifact in your library, not just its own (read-only)"
    ),
    host_data_grants.EXPORT_SNAPSHOT: "copies a redacted snapshot of your data into its folder",
    host_data_grants.EXPORT_SESSIONS: (
        "copies your chat sessions, and kiro-cli's session files on request, redacted,"
        " into its folder"
    ),
    host_data_grants.EXPORT_SESSIONS_ATTACHMENTS: (
        "adds the pictures shared in those chats to that copy; credentials are removed"
        " from text, not from images"
    ),
    host_data_grants.EXPORT_CONVERSATIONS: "adds kiro-cli's conversations, redacted, to that copy",
}

_BROWSER_VERB_WORDS = {
    "view": "see the page you and the Bot are browsing",
    "read": "read that page",
    "act": "click and type for you",
}


#: What each built-in an App may list for unattended turns does
#: (``crew_api_grant.UNATTENDED_BUILTINS``), as the trust prompt says it
#: (``website/src/components/appstore/crewApiScopes.tsx``).
_UNATTENDED_TOOL_WORDS = {
    "fs_read": "read files on this computer",
    "fs_write": "create and change files on this computer",
    "execute_bash": "run any command on this computer",
    "grep": "search inside files on this computer",
    "glob": "find files on this computer by name",
    "web_fetch": "open web pages",
    "web_search": "search the web",
    "use_aws": "run AWS commands with your AWS sign-in",
    "code": "look up definitions and references in code on this computer",
    "use_subagent": "hand parts of the work to helper agents",
    "knowledge": "search and add to your knowledge bases",
}


def _unattended_tool_words(tool: str) -> str:
    """*tool* with what it does: a listable built-in's words, or an MCP tool's add-on."""
    if tool.startswith("@") and "/" in tool:
        server, _, name = tool[1:].partition("/")
        return f"{tool} (use \u201c{name}\u201d from the add-on \u201c{server}\u201d)"
    words = _UNATTENDED_TOOL_WORDS.get(tool, f"use the built-in tool \u201c{tool}\u201d")
    return f"{tool} ({words})"


def not_given_lines(
    manifest: AppManifest,
    header: str = "  Not given: waits for you on the app's page in the dashboard:",
) -> list[str]:
    """The lines naming the ``crewApi`` scopes an install from the terminal leaves not
    given: it shows no box to tick, so each ``TICKED_ONLY_SCOPES`` scope the app asks for
    waits for the owner on the app's page. None when there is none. *header*: the
    first line, for a summary that does not know whether the owner gave them since."""
    from kiro_crew.apps.crew_api_grant import TICKED_ONLY_SCOPES, crew_api_grant_entries

    asked = crew_api_grant_entries(manifest.permissions)["crewApi"]
    if not (not_given := [s for s in asked if s in TICKED_ONLY_SCOPES]):
        return []
    return [header] + [f"             {scope}" for scope in not_given]


def format_permissions_summary(manifest: AppManifest) -> str:
    """Format a human-readable permissions summary for display during install."""
    perms = manifest.permissions
    lines: list[str] = []

    if perms.mcpTools:
        lines.append(f"  MCP Tools: {', '.join(perms.mcpTools[:5])}")
        if len(perms.mcpTools) > 5:
            lines.append(f"             ... and {len(perms.mcpTools) - 5} more")
    if perms.storage:
        lines.append("  Storage:   app-scoped data directory")
    if perms.network:
        lines.append("  Network:   outbound HTTP access")
    # A JSON ``false`` or ``null`` is stored as the text "False" / "None" (the stored
    # form is signed, so it stays): neither requests memory, the same rule as the
    # store page's ``memoryRequested``.
    if perms.memory.strip().lower() not in ("", "false", "none"):
        lines.append(f"  Memory:    {perms.memory}")
    if perms.cron:
        lines.append("  Cron:      scheduled agent jobs")
    if perms.chatSlots:
        lines.append("  Chat:      runs its own chat sessions, listed under the app")
    if perms.hiddenSessions:
        lines.append("  Chat list: keeps its own chats out of your session list")
    if perms.sandboxedChildren:
        lines.append(
            "  Programs:  runs long-lived programs of its own, sandboxed and resource-limited"
        )
    if perms.chatLaunch is not None:
        launch = perms.chatLaunch
        where = f" in the {launch.folder!r} folder" if launch.folder else ""
        lines.append(f"  Chats:     may open chats for you with {', '.join(launch.agents)}{where}")
        modes = ", ".join(launch.memory_modes)
        keys = f"chat keys start with {launch.key_prefix!r}"
        if launch.own_key:
            keys = (
                f"the chat key is {launch.key_prefix[:-1]!r} or starts with {launch.key_prefix!r}"
            )
        lines.append(f"             {keys}; memory: {modes}")
    if perms.workerAutoApprove:
        lines.append("  Auto-approve: tool calls in its own background sessions (bounded)")
    if perms.reachableByUserSessions:
        verbs = " and ".join(perms.reachableByUserSessions)
        lines.append(f"  Your chats: may {verbs} the sessions this app runs")
    if perms.desktopCapabilities:
        words = ", ".join(_DESKTOP_CAPABILITY_WORDS[c] for c in perms.desktopCapabilities)
        lines.append(f"  Desktop:   may {words}")
    if perms.browser:
        words = ", ".join(_BROWSER_VERB_WORDS[v] for v in perms.browser)
        lines.append(f"  Browser:   asks to {words} (approved later on the app's page)")
    if perms.webhookSource:
        lines.append(
            f"  Webhooks:  accepts requests from outside services, which can start work"
            f" (security-policy name {manifest.name!r})"
        )
    if perms.mcpInventory:
        lines.append("  MCP:       sees the names of your MCP servers and their tools, never their")
        lines.append("             commands or settings, and may start one you turned on to")
        lines.append("             list its tools")
    if perms.githubCli:
        lines.append("  GitHub:    the gateway runs these gh commands for it with your gh login;")
        lines.append("             the app gets their redacted output, never your token:")
        lines.extend(f"             {command}" for command in perms.githubCli)
    if perms.crewApi:
        from kiro_crew.apps.crew_api_grant import (
            TICKED_ONLY_SCOPES,
            installed_scopes,
            unattended_tools,
        )

        every_scope = installed_scopes(perms.crewApi)
        if crew_scopes := [s for s in every_scope if s not in TICKED_ONLY_SCOPES]:
            lines.append("  Crew API:  calls the Crew API as itself with these scopes, from its")
            lines.append("             backend; it reaches only what its own grant made:")
            lines.extend(f"             {scope}" for scope in crew_scopes)
        # Shown for an app already installed too, whose owner may have given them since.
        lines.extend(
            not_given_lines(manifest, "  Optional:  given only once you tick it on the app's page:")
        )
        if crew_tools := unattended_tools(perms.crewApi):
            where = " and in work it gives its own Bots" if perms.members else ""
            lines.append(f"  Unasked:   in the chats it starts{where},")
            lines.append("             it may do these without asking you;")
            lines.append("             every other call follows your usual approval rules:")
            lines.extend(f"             {_unattended_tool_words(tool)}" for tool in crew_tools)
            if perms.members:
                lines.append("             In work it gives its own Bots, it does so only once")
                lines.append("             you have approved that too;")
                lines.append("             the app's page shows what still waits.")
    if perms.awsCli:
        lines.append("  AWS:       runs these AWS commands with your AWS profiles; a command")
        lines.append("             that costs money runs only after you confirm that service")
        lines.append("             for the AWS account:")
        lines.extend(f"               aws {entry}" for entry in perms.awsCli)
    if perms.workflows:
        lines.append("  Workflows: runs these workflows it ships, as itself, under your approval")
        lines.append("             rules and its own limits; their agents get none of the")
        lines.append("             gateway's own tools:")
        lines.extend(f"             {workflow}" for workflow in perms.workflows)
    if perms.members:
        lines.append("  Bots:      adds bots of its own to your crew, gives them work and removes")
        lines.append("             them again; never changes or removes a bot you made or")
        lines.append("             another app's")
    if perms.unattended:
        lines.append("  Unattended: runs its own agents with nobody watching; a tool call runs")
        lines.append("             only when the task allows that tool, every file it touches")
        lines.append("             is in the app's own folder and your policy allows it; any")
        lines.append("             other call is refused, never asked")
    if perms.slack:
        lines.append("  Slack:     posts and edits its own messages in the Slack channels you set")
        lines.append("             up in Settings → Messaging Channels → Slack, and replies under")
        lines.append("             a thread it started; never another message or channel")
    if perms.pods:
        lines.append("  Pods:      reads a running pod's API and writes its chats as you,")
        lines.append("             so an agent can drive them with no click (turn on YOLO, open")
        lines.append("             chats, send messages), and gives you a pod's sign-in link")
        lines.append("             when you open it; only for a pod on this computer running")
        lines.append("             the checkout it names, never another clone's pod.")
        lines.append("             On a Linux host without systemd it also lists pods, reads")
        lines.append("             any pod's status and logs, starts a pod for a checkout it")
        lines.append("             names, and restarts and deletes a pod running that checkout.")
        lines.append("             The pod runs the code in that checkout outside the sandbox,")
        lines.append("             so that code can read and change your files")
    if perms.pullRequests:
        lines.append("  Pull requests: reads a pull request your code site sign-in can see,")
        lines.append("             with its checks and review comments; never changes one")
    if perms.hosts:
        lines.append("  Hosts:     launches remote machines in your AWS account with a profile you")
        lines.append("             registered, and removes the ones it launched, within your")
        lines.append("             app_hosts limits; never your own machines")
    if perms.webhookConnections:
        lines.append("  Webhook connections: makes webhook tokens for its own Bots and chats;")
        lines.append("             a program with one sends messages there, and a message can")
        lines.append("             start work; never to another chat")
    host_data = [_HOST_DATA_WORDS[e] for e in host_data_grants.declared_host_data(perms.hostData)]
    if host_data:
        lines.append("  Your data: the gateway, for it:")
        lines.extend(f"             {words}" for words in host_data)
    if harness_requirements.declared_requirements(perms.harnessRequirements):
        lines.append(f"  Harness:   {harness_requirements.INSTALL_WORDS}")

    if not lines:
        return "  No special permissions required"
    return "\n".join(lines)
