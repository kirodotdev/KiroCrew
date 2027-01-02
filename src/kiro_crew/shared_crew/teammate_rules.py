"""What only the Crew's owner may do: the one table a Shared Crew teammate is held to.

A teammate has the owner's rights. The exceptions are the rows of :data:`OWNER_RULES`,
and each names one of two reasons (:class:`Reason`):

* ``SECURITY``: a security setting, which decides who reaches this Crew, what an agent
  may do here, which credentials exist or which code and account the host runs with;
* ``IRREVERSIBLE``: it destroys something of the owner's that nothing here can restore.

An action no row covers is open to a teammate. To keep a new action for the owner, add a
row here; to open one, remove its row. No handler lists paths of its own.

The table is data and this module asks nothing about a caller: who counts as a teammate
is :mod:`kiro_crew.shared_crew.teammate_access`, and
:mod:`kiro_crew.shared_crew.teammate_gate` applies the table to every request, so a row
holds whatever its route's handler checks.
``test/test_teammate_rules.py`` holds each row against the registered routes.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Final

__all__ = [
    "ANY",
    "OWNER_RULES",
    "OwnerRule",
    "Reason",
    "ROUTINES_START",
    "STEER_KEEPS_CHAT_MODE",
    "WRITES",
    "is_owner_only",
    "owner_only_actions",
    "owner_rule_for",
    "owner_rule_for_config_key",
]


class Reason(str, Enum):
    """Why an action stays the owner's."""

    SECURITY = "security"
    IRREVERSIBLE = "irreversible"


#: Every method, reads included.
ANY: Final[frozenset[str]] = frozenset()
#: Every method but the reads.
WRITES: Final = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_READS = frozenset({"GET", "HEAD"})
_DELETE = frozenset({"DELETE"})
_POST = frozenset({"POST"})


#: A ``{name}`` segment as :func:`re.escape` writes it.
_PLACEHOLDER: Final = re.compile(r"(?<=/)\\\{[^/]+\\\}(?=/|\Z)")


def _compile(pattern: str) -> re.Pattern[str]:
    """``{name}`` is one path segment; a trailing ``/**`` is the path and all below it."""
    base, subtree = (pattern[:-3], True) if pattern.endswith("/**") else (pattern, False)
    body = _PLACEHOLDER.sub("[^/]+", re.escape(base))
    return re.compile(r"\A" + body + (r"(?:/.*)?" if subtree else r"/?") + r"\Z", re.S)


@dataclass(frozen=True)
class OwnerRule:
    """One action only the Crew's owner may take."""

    #: ``<area>.<verb>``, the name the dashboard reads in ``owner_only_actions``.
    action: str
    reason: Reason
    #: Route patterns, as :func:`_compile` reads them.
    paths: tuple[str, ...] = ()
    methods: frozenset[str] = WRITES
    #: Config keys: a key is covered when it is one of these or under one.
    config_roots: tuple[str, ...] = ()
    #: The handler module that refuses a teammate itself, for a rule the path cannot
    #: decide (it admits this machine's own tailnet user, or answers in its own shape).
    #: The owner gate leaves such a row to that handler.
    held_in: str = ""
    #: A query flag the action needs: without it the route does something else.
    query_flag: str = ""
    #: A teammate may still do this to a session they started.
    except_own_session: bool = False
    _patterns: tuple[re.Pattern[str], ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_patterns", tuple(_compile(p) for p in self.paths))

    def asked_by(self, query: Mapping[str, str] | None) -> bool:
        """Whether *query* asks for this action: any value of the flag but a plain no."""
        if not self.query_flag:
            return True
        value = (query or {}).get(self.query_flag, "")
        return value.strip().lower() not in ("", "0", "false", "no")

    def covers(self, method: str, path: str) -> bool:
        """Whether *method* on *path* is this action. An unknown method is a write."""
        if self.methods == WRITES:
            applies = method not in _READS
        else:
            applies = not self.methods or method in self.methods
        return applies and any(pattern.match(path) for pattern in self._patterns)


#: A steered sub-agent run keeps following its chat's mode (:func:`is_owner_only`).
STEER_KEEPS_CHAT_MODE: Final = "subagent.steer_keeps_chat_mode"
#: Start, resume or trust a routine. Its paths are every job's, so only the job's handler,
#: which has read the job, can say whether the row holds.
ROUTINES_START: Final = "routines.start"

_CHANNELS = (
    "slack",
    "telegram",
    "discord",
    "feishu",
    "imessage",
    "teams",
    "webex",
    "wecom",
    "weixin",
    "whatsapp",
)

OWNER_RULES: Final[tuple[OwnerRule, ...]] = (
    # -- who reaches this Crew ---------------------------------------------------
    OwnerRule(
        "people.manage",
        Reason.SECURITY,
        (
            "/api/shared-crew/preview",
            "/api/shared-crew/ssm/**",
            "/api/shared-crew/tailscale/**",
            "/api/shared-crew/access/first-share/ack",
        ),
        held_in="kiro_crew.shared_crew.routes_invites",
    ),
    OwnerRule(
        "phone.connect",
        Reason.SECURITY,
        (
            "/api/tailnet/mobile/configure",
            "/api/tailnet/mobile/clear-overrides",
            "/api/tailnet/mobile/publish",
            "/api/tailnet/mobile/unpublish",
        ),
        held_in="kiro_crew.dashboard.handlers.tailnet_mobile",
    ),
    # Only the host machine turns it back on, so a teammate could shut everyone out.
    OwnerRule("remote_control.write", Reason.SECURITY, ("/api/remote-control",)),
    OwnerRule(
        "slack_access.write",
        Reason.SECURITY,
        ("/api/slack/shared-access/**", "/api/slack/owner-claim/**"),
    ),
    OwnerRule("connected_computers.write", Reason.SECURITY, ("/api/connected-computers/local/**",)),
    OwnerRule(
        "connected_computers.devices",
        Reason.SECURITY,
        ("/api/connected-computers/devices/**",),
    ),
    # A channel connection holds the channel's token and the list of who may write to it.
    OwnerRule(
        "channels.connect",
        Reason.SECURITY,
        (
            *(f"/api/{channel}/config" for channel in _CHANNELS),
            "/api/channels/weixin/**",
            "/api/channels/whatsapp/**",
            "/api/messaging/teams",
        ),
    ),
    # ``POST …/channels/restart`` stays open: it changes nothing in the connection.
    OwnerRule(
        "bot_channels.connect",
        Reason.SECURITY,
        ("/api/members/{slug}/channels/{kind}",),
        methods=frozenset({"PUT", "DELETE"}),
    ),
    OwnerRule("webhooks.switch", Reason.SECURITY, ("/api/webhooks/switch",)),
    # A connection's token starts turns with no sign-in; the calls that change one answer it.
    OwnerRule("webhooks.connections", Reason.SECURITY, ("/api/webhooks/tokens/**",)),
    OwnerRule(
        "config.access",
        Reason.SECURITY,
        config_roots=(
            "dashboard.shared_crew",
            "dashboard.tailscale",
            "dashboard.entry_port",
            "instances",
            "tunnel",
        ),
    ),
    # -- what an agent may do here -----------------------------------------------
    # A tool grant (``/api/security/tool-grants``, a card's "Always allow this tool") is
    # open: a teammate writes it for the whole machine, as the owner does (a maintainer's
    # ruling).
    OwnerRule(
        "security_policy.write",
        Reason.SECURITY,
        (
            "/api/security/denied-commands/**",
            "/api/security/soft-confirm/**",
            "/api/security/soft-confirm-all",
            "/api/security/mcp-body-fields",
            "/api/security/safety-switches",
            "/api/security/trusted-apps/**",
            "/api/security/trusted-registries/**",
            "/api/redaction/allowed-hosts",
            "/api/apps/{name}/owner-ceilings/{file}",
        ),
    ),
    # A held edit can carry any key, the ones above included.
    OwnerRule("config_pending.resolve", Reason.SECURITY, ("/api/security/config-pending/**",)),
    OwnerRule("bots_missing.resolve", Reason.SECURITY, ("/api/security/bots-missing/**",)),
    OwnerRule(
        "config.security",
        Reason.SECURITY,
        config_roots=(
            "security",
            "agent.session_control",
            # The keys a harness signs in with.
            "agent.deepseek_env",
            "agent.strands_env",
            "agent.strands_providers",
            # Whose browser logins an agent acts with.
            "browser.choice",
            "browser.isolation",
            "browser.credentials",
            "browser.live.mask_passwords",
            "browser.local_network_access",
            # What the owner's own Mac panel runs without asking.
            "computer_use.desktop_agent.start_mode",
            "dashboard.browser_local_origins",
            "dashboard.feature_previews.pod_host_sign_in",
            "dashboard.sso_login_flags",
            "dashboard.terminal.shell",
            "skills.approval_required",
            # Which engine new loops arm on, and so which rights their wakes run with.
            "channel_servers.loops_on_schedule",
            # When a schedule's wake is judged against policy.
            "channel_servers.wake_policy_at_claim",
            # Whether other programs' messages wait on disk and run unattended later.
            "channel_servers.webhook_wake_inbox",
            # Whether a schedule missed just before a start still wakes its chat, late.
            "channel_servers.missed_minute_at_start",
            # Whether a conductor's patrol wake waits on disk and is sent after a restart.
            "channel_servers.patrol_wake_outbox",
        ),
    ),
    OwnerRule(
        "credential_redaction.write",
        Reason.SECURITY,
        ("/api/security/credential-redaction", "/api/security/redacted-value"),
        held_in="kiro_crew.dashboard.handlers.credential_redaction",
    ),
    # Lets agents see and drive the host's desktop.
    OwnerRule(
        "computer_use.write",
        Reason.SECURITY,
        ("/api/computer-use/config", "/api/computer-use/setup"),
    ),
    # Sends chats, memories or usage records to a service outside this machine.
    OwnerRule(
        "data_sharing.consent",
        Reason.SECURITY,
        ("/api/decisions/consent", "/api/decisions/provider/**", "/api/memory/provider"),
        config_roots=("telemetry", "memory.cloud_sync_enabled"),
    ),
    # Lets a project folder's own skills, hooks and MCP servers into its chats.
    OwnerRule(
        "project_code.trust",
        Reason.SECURITY,
        (
            "/api/skills/-/trust",
            "/api/project-hooks/consent",
            "/api/mcp/project-servers/approve",
        ),
    ),
    OwnerRule("app_bot_grants.write", Reason.SECURITY, ("/api/apps/{name}/bot-grants",)),
    # Answers an app's later owner actions for the owner. Ending one stays open.
    OwnerRule(
        "owner_actions.grant",
        Reason.SECURITY,
        ("/api/owner-actions/grants",),
        held_in="kiro_crew.owner_actions.cards",
    ),
    # Lets agents act with the owner's own AWS or ssh credentials.
    OwnerRule(
        "owner_credentials.consent",
        Reason.SECURITY,
        ("/api/aws/consent", "/api/ssh-agent/consent"),
    ),
    # A summary's yes is standing consent to send a Bot's page data to a model with no
    # one watching, and data sent cannot be recalled. Taking it back stays open: the
    # handler reads the body (``"on": false``).
    OwnerRule(
        "members.dashboard_summary_on",
        Reason.SECURITY,
        ("/api/members/{slug}/dashboard/summaries/on",),
        held_in="kiro_crew.dashboard.handlers.member_dashboard_refresh",
    ),
    # Applies a change card that widens what an agent may do. The press rides the
    # settings routes every card uses, so no path decides it; any other card stays open.
    OwnerRule(
        "change_card.widen_press",
        Reason.SECURITY,
        held_in="kiro_crew.dashboard.handlers.change_cards_press_rules",
    ),
    OwnerRule(
        "yolo.acknowledge",
        Reason.SECURITY,
        ("/api/chat/yolo-ack",),
        methods=ANY,
        held_in="kiro_crew.dashboard.handlers.yolo_ack",
    ),
    OwnerRule(
        "job_deny_rules.allow",
        Reason.SECURITY,
        ("/api/crons/{job_id}/deny-rules",),
        held_in="kiro_crew.dashboard.handlers.job_deny_rules",
    ),
    # A routine works in the owner's own apps, and on Trust with nobody asked. Any other job is
    # a teammate's to change and start, so the handler asks once it has read the job.
    OwnerRule(
        ROUTINES_START,
        Reason.SECURITY,
        ("/api/crons/{job_id}", "/api/crons/{job_id}/run", "/api/crons/{job_id}/enable"),
        methods=frozenset({"PATCH", "POST"}),
        held_in="kiro_crew.dashboard.handlers.cron_shared",
    ),
    OwnerRule(
        "soft_confirm.allow",
        Reason.SECURITY,
        ("/api/security/soft-confirm-allows",),
        held_in="kiro_crew.dashboard.handlers.soft_confirm_rows",
    ),
    OwnerRule(
        "workflow_apps.allow",
        Reason.SECURITY,
        ("/api/workflows/definitions/{ref}/apps",),
        held_in="kiro_crew.dashboard.handlers.workflows",
    ),
    # -- credentials that would outlive a teammate's access ----------------------
    # Which stored secret or AWS profile agents and sign-ins use. An MCP store source's key
    # is one, and its address says who gets that key. The vault itself and the
    # webhook tokens are refused by the relay limits (``teammate_access``).
    OwnerRule(
        "saved_credentials.write",
        Reason.SECURITY,
        (
            "/api/aws/project-profile",
            "/api/mcp/client-secret/**",
            "/api/mcp/sources/**",
            "/api/connections/oauth-clients/{slug}",
            "/api/connections/{slug}/access-token",
            "/api/deploy/profiles/**",
            "/api/deploy/config",
        ),
    ),
    OwnerRule("cron_secrets.grant", Reason.SECURITY, ("/api/crons/{id}/secrets",), methods=ANY),
    # Start now on a queued chat turn trades another person's wait for the caller's.
    OwnerRule("start_now.use", Reason.SECURITY, ("/api/chat/slots/{slot}/start-now",), methods=ANY),
    # The archive holds the raw config and settings documents, and an import replaces them.
    OwnerRule(
        "crew_backup.transfer",
        Reason.SECURITY,
        ("/api/portability/export", "/api/portability/import"),
        methods=ANY,
    ),
    # A note the gateway pushes is posted to the rows in the Web Push store, and a row
    # names no subscriber, so a revoke has nothing to find a teammate's row by. Reading
    # the public key and taking a subscription out stay open.
    OwnerRule("web_push.subscribe", Reason.SECURITY, ("/api/notifications/push/subscribe",)),
    OwnerRule(
        "api_access.manage",
        Reason.SECURITY,
        ("/v1/crew/owner/grants/**", "/v1/crew/owner/grant-requests/**"),
        held_in="kiro_crew.dashboard.crew_api_grant_requests",
    ),
    # An answer says what the owner's agent may do next, and a link can hold a sign-in.
    OwnerRule(
        "chat_questions.answer",
        Reason.SECURITY,
        ("/v1/crew/owner/questions/**",),
        methods=ANY,
        held_in="kiro_crew.dashboard.crew_api_questions",
    ),
    # An answer says what the Bot does next, as for the questions above. The Owner tier of the
    # Crew API is the owner's alone (rfc-crew-api.md, section 2, rule 5), so a teammate gets
    # 403 here and answers cards in the dashboard.
    OwnerRule(
        "decision_cards_api.answer",
        Reason.SECURITY,
        ("/v1/crew/owner/decision-cards/**",),
        methods=ANY,
        held_in="kiro_crew.dashboard.crew_api_decision_cards",
    ),
    # The settings say which code and account the host runs with.
    OwnerRule(
        "gateway_settings.access",
        Reason.SECURITY,
        ("/v1/crew/owner/settings",),
        methods=ANY,
        held_in="kiro_crew.dashboard.crew_api_owner_settings",
    ),
    # -- the owner's machine and accounts ----------------------------------------
    OwnerRule(
        "terminal.use", Reason.SECURITY, ("/api/terminal/**", "/api/ws/terminal/**"), methods=ANY
    ),
    OwnerRule(
        "managed_environments.use",
        Reason.SECURITY,
        ("/api/managed-environments/**",),
        methods=ANY,
    ),
    OwnerRule("hosts.attach", Reason.SECURITY, ("/api/hosts/attached/**",), methods=ANY),
    # Chooses the code the gateway runs next.
    OwnerRule(
        "gateway.cutover",
        Reason.SECURITY,
        ("/api/gateway/live-target/cutover/**", "/api/gateway/live-target/restore/**"),
        methods=ANY,
    ),
    OwnerRule(
        "desktop.watch",
        Reason.SECURITY,
        ("/api/computer-use/live/**", "/api/computer-use/desktop-agent/**"),
        methods=ANY,
    ),
    OwnerRule("kiro_memory.read", Reason.SECURITY, ("/api/memory/kiro/**",), methods=ANY),
    # Reads, loads or deletes the memory this Crew keeps in the owner's Kiro account,
    # with the owner's sign-in. The handler also refuses an internal caller, an app
    # token and a relayed pane, and answers each in its own shape.
    OwnerRule(
        "account_memory.manage",
        Reason.SECURITY,
        (
            "/api/memory/cloud-restore/instances",
            "/api/memory/cloud-sync/**",
            "/api/instances/{id}/memory-erase",
        ),
        methods=ANY,
        held_in="kiro_crew.dashboard.handlers.launch_sources",
    ),
    # A new Crew's one load of account memory, named in the launch request's body
    # (``memory_source_instance_id``). A launch without one stays open to a teammate,
    # so the path cannot decide it and the handler refuses.
    OwnerRule(
        "account_memory.launch_source",
        Reason.SECURITY,
        ("/api/cloud/launch",),
        methods=_POST,
        held_in="kiro_crew.dashboard.handlers_cloud",
    ),
    OwnerRule(
        "kiro_account.write",
        Reason.SECURITY,
        (
            "/api/kas-login/device",
            "/api/kas-login/loopback",
            "/api/kas-login/logout",
            "/api/kas-login/api-key/**",
        ),
        held_in="kiro_crew.dashboard.handlers.kas_login",
    ),
    OwnerRule(
        "pod_sign_in.write",
        Reason.SECURITY,
        ("/api/pods/sign-in/**",),
        held_in="kiro_crew.dashboard.handlers.pod_sign_in",
    ),
    # Steering a sub-agent is open; what stays the owner's is that the steered run keeps
    # following its chat's mode (Trust, Approve for me). A dashboard steer names no session
    # the run belongs to, so a teammate's steer cannot be told to be about their own work:
    # it ends that following (``deny_override.asked_work_follows`` asks this row). The
    # retry and Kiro Workflows routes that direct a run read the same answer.
    OwnerRule(
        STEER_KEEPS_CHAT_MODE,
        Reason.SECURITY,
        ("/api/spawn/{agent_id}/steer",),
        methods=_POST,
        held_in="kiro_crew.dashboard.deny_override",
    ),
    # -- gone for good -----------------------------------------------------------
    OwnerRule(
        "session.delete",
        Reason.IRREVERSIBLE,
        # Deleting a channel deletes its transcript.
        ("/api/sessions/{key}", "/api/channels/{id}"),
        methods=_DELETE,
        except_own_session=True,
    ),
    OwnerRule("sessions.clear", Reason.IRREVERSIBLE, ("/api/sessions",), methods=_DELETE),
    # Moving sessions to the trash stays open: the trash can be restored.
    OwnerRule(
        "session_trash.empty",
        Reason.IRREVERSIBLE,
        ("/api/system/session-storage/empty",),
        methods=_POST,
    ),
    OwnerRule(
        "bot.delete",
        Reason.IRREVERSIBLE,
        (
            "/api/agents/{name}",
            "/api/agents/b64/{name_b64}",
            "/v1/crew/owner/bots/{slug}",
        ),
        methods=_DELETE,
    ),
    OwnerRule(
        "artifact.delete",
        Reason.IRREVERSIBLE,
        ("/api/artifacts/{slug}", "/v1/crew/artifacts/{artifact_id}"),
        methods=_DELETE,
    ),
    # Without the flag the folder's artifacts move up to its parent.
    OwnerRule(
        "artifact_folder.delete_contents",
        Reason.IRREVERSIBLE,
        ("/api/artifact-folders/{id}",),
        methods=_DELETE,
        query_flag="delete_contents",
    ),
    # Documents someone wrote. A schedule, a hook, a folder or a tag is set up again.
    OwnerRule(
        "library.delete",
        Reason.IRREVERSIBLE,
        (
            "/api/skills/{name}",
            "/api/prompts/{name}",
            "/api/steering/{key}",
            "/api/agents/detail/{name}",
            "/api/knowledge/items/{id}",
            "/api/knowledge/sources/{id}",
        ),
        methods=_DELETE,
    ),
    # An uninstall that keeps the app's data stays open; the body field decides.
    OwnerRule(
        "app_data.delete",
        Reason.IRREVERSIBLE,
        ("/api/apps/{name}/uninstall",),
        held_in="kiro_crew.apps.routes_uninstall",
    ),
    # Deletes the stack and its disk from the owner's AWS account.
    OwnerRule("remote_crew.delete", Reason.IRREVERSIBLE, ("/api/cloud/{tag}",), methods=_DELETE),
)


def owner_rule_for(
    method: str, *paths: str, query: Mapping[str, str] | None = None
) -> OwnerRule | None:
    """The row that keeps *method* on any of *paths* the owner's, or ``None``.

    A caller passes the request path and the matched route's own pattern, so a name
    that holds a slash still finds its row.
    """
    method = (method or "GET").upper()
    for path in paths:
        for rule in OWNER_RULES:
            if path and rule.covers(method, path) and rule.asked_by(query):
                return rule
    return None


def owner_rule_for_config_key(key: str) -> OwnerRule | None:
    """The row that keeps config key *key* the owner's, or ``None``.

    Besides each row's ``config_roots``: an allow-list or DM policy by its name (a
    segment starting ``allow``, or ``dm_policy``) and the agent sandbox's keys (a
    segment starting ``sandbox``), so a key added later is covered without a row.
    """
    if not isinstance(key, str) or not key:
        return None
    for rule in OWNER_RULES:
        if any(key == root or key.startswith(root + ".") for root in rule.config_roots):
            return rule
    segments = key.split(".")
    if any(s.startswith("allow") or s == "dm_policy" for s in segments):
        return _BY_ACTION["config.access"]
    if any(s.startswith("sandbox") for s in segments):
        return _BY_ACTION["config.security"]
    return None


_BY_ACTION: Final = {rule.action: rule for rule in OWNER_RULES}


def is_owner_only(action: str) -> bool:
    """Whether a row keeps *action* the owner's, for a handler that holds its own row."""
    return action in _BY_ACTION


def owner_only_actions() -> list[str]:
    """Every action a teammate is refused, for the dashboard to hide its control."""
    return [rule.action for rule in OWNER_RULES]
