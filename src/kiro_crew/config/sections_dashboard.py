"""The ``dashboard`` section DTO, its Jira and link-rule records, and its bounds.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import overload

from kiro_crew.config.fields import _meta
from kiro_crew.config.sections_dashboard_favorites import SESSION_FAVORITES_MAX, SessionFavorite
from kiro_crew.config.sections_limits import (
    CHAT_ENTRY_CACHE_BYTES_DEFAULT,
    CHAT_ENTRY_CACHE_ENTRIES_DEFAULT,
    WARM_TASK_BRIEF_AWAY_MINUTES_DEFAULT,
)
from kiro_crew.config.sections_shared_crew import SharedCrewConfig
from kiro_crew.config.sections_tailnet import TailscaleConfig

# The terminal apps the desktop shell can open in a project directory
# (``dashboard.terminal.external_app``), by id. Must equal the ids of
# ``TERMINALS`` in ``website/electron/external-terminal.js``, which maps each id
# to its fixed install paths and pinned argv; test_external_terminal_gate.py
# pins the two lists equal.
EXTERNAL_TERMINAL_APPS: tuple[str, ...] = (
    "alacritty",
    "ghostty",
    "gnome-terminal",
    "kitty",
    "konsole",
    "wezterm",
    "xfce4-terminal",
)

# The modes ``dashboard.default_approval_mode`` can turn on: the picker's "All
# chats" mode, which a plain chat the owner starts from the dashboard opens on
# (``dashboard.chat_default_mode``) and which every open chat the owner drives
# takes when it is set (``dashboard.mode_scope``). ``yolo`` is set in
# Settings > Security, never as All chats.
DEFAULT_APPROVAL_MODES: tuple[str, ...] = ("normal", "trust_reads", "approve_for_me", "trust")
# All chats is off: no pill is lit, new chats open on Normal, and no open chat is
# changed. Pressing the lit pill stores it; a config with no value reads as it.
ALL_CHATS_OFF = "off"
# Normal turned on for all chats by a press. Stored apart from a bare "normal",
# which every config saved before ``off`` existed holds as the old default (a
# full save writes each field), so a bare "normal" reads as off.
ALL_CHATS_NORMAL = "normal_all_chats"
# Every value ``dashboard.default_approval_mode`` stores.
ALL_CHATS_VALUES: tuple[str, ...] = (
    ALL_CHATS_OFF,
    ALL_CHATS_NORMAL,
    *(mode for mode in DEFAULT_APPROVAL_MODES if mode != "normal"),
)
# What the picker and ``PUT /api/dashboard/config`` name: ``off`` or a mode.
ALL_CHATS_CHOICES: tuple[str, ...] = (ALL_CHATS_OFF, *DEFAULT_APPROVAL_MODES)


def all_chats_stored(choice: str) -> str:
    """The stored value for *choice* (``off`` or a mode): Normal is its own token."""
    return ALL_CHATS_NORMAL if choice == "normal" else choice


def all_chats_choice(stored: str) -> str:
    """The picker's name for a stored value: ``off`` or the mode that is on."""
    return "normal" if stored == ALL_CHATS_NORMAL else stored


# Feature previews that run only while each preview they name is on too. The
# stored switches are never changed for it: a dependent whose prerequisite is off
# stays saved and reads as off (``edition_locks.preview_on``) until the person
# turns the prerequisite on. ``PREVIEW_REQUIRES`` in
# ``website/src/utils/previewFlags.ts`` is the dashboard's copy, and
# test_feature_previews_config.py pins the two equal.
#: A renamed Feature Preview: a config that saved the old name reads as the new one
#: (``loader_builders._feature_previews``), so the person's switch survives.
LEGACY_FEATURE_PREVIEW_ALIASES: dict[str, str] = {"channel_servers": "slack_v2"}

FEATURE_PREVIEW_REQUIRES: dict[str, tuple[str, ...]] = {
    "slack_v2": ("mcp_events",),
    "wecom_v2": ("mcp_events",),
}

#: Feature previews that read as on while the config does not name them. A person's
#: own ``false`` still turns one off, and an LTS build still reads every preview as
#: off (``edition_locks.feature_previews``). The dashboard reads the loaded value
#: from the config, so it has no copy of this list. ``installed_app_crew_api`` is
#: on by the owner's decision in docs/decisions (an App that declares no
#: ``permissions.crewApi`` gets no grant, so it changes nothing for one).
FEATURE_PREVIEW_DEFAULT_ON: tuple[str, ...] = ("installed_app_crew_api",)

#: Feature previews that read as off while a config layer cannot be read, since it may
#: hold the owner's ``false`` (``edition_locks.effective_previews``): each default-on one,
#: ``ask_kiro_crew``, whose desktop app holds a global shortcut on this answer, and
#: ``bot_messaging``, whose built-in chat server must respect an unread opt-out.
FEATURE_PREVIEW_NEEDS_WHOLE_CONFIG: tuple[str, ...] = (
    *FEATURE_PREVIEW_DEFAULT_ON,
    "ask_kiro_crew",
    "bot_messaging",
)


def previews_replacing_non_object(previews: dict) -> dict:
    """*previews* as it replaces a stored ``dashboard.feature_previews`` that is not an object.

    Such a value reads as every preview off (``loader_builders._feature_previews``), so
    each ``FEATURE_PREVIEW_DEFAULT_ON`` name the new map does not set, under its own or
    an older name, is set to ``false`` and keeps reading as off.
    """
    named = set(previews) | {
        new for old, new in LEGACY_FEATURE_PREVIEW_ALIASES.items() if old in previews
    }
    return {
        **{name: False for name in FEATURE_PREVIEW_DEFAULT_ON if name not in named},
        **previews,
    }


def dashboard_replacing_non_object(dashboard: dict) -> dict:
    """*dashboard* as it replaces a stored ``dashboard`` section that is not an object.

    Such a section reads as every default-on preview off, so the new map's
    ``feature_previews`` keeps them off: a map there goes through
    :func:`previews_replacing_non_object`, an absent one becomes each of them ``false``
    and any other value is kept, since it reads as off already.
    """
    previews = dashboard.get("feature_previews", {})
    if not isinstance(previews, dict):
        return dashboard
    return {**dashboard, "feature_previews": previews_replacing_non_object(previews)}


# The local editors the Markdown panel's "Open in <editor>" row can target
# (``dashboard.remote_editor.editor``). Each id is the URL scheme of an editor
# that keeps the ``vscode-remote`` authority, so the row's link is
# ``<id>://vscode-remote/ssh-remote+<host><absolute path>:1``. The dashboard's own list,
# with each editor's name, is ``REMOTE_EDITORS`` in
# ``website/src/utils/remoteEditorUrl.ts``; keep the two equal.
REMOTE_EDITOR_IDS: tuple[str, ...] = ("vscode", "kiro")
# ``dashboard.remote_editor.host``: a DNS name or ``~/.ssh/config`` alias, the
# grammar the desktop app's editor-link check takes (``HOSTNAME_RE`` in
# ``website/electron/validation.js``). Nothing that adds URL structure after
# ``ssh-remote+``, and no leading ``-`` the editor's ssh could read as an option.
# One label (an alias may hold `_`), then any number of `.label`; written out so
# the module defines no private helper name the `sections` facade must re-export.
REMOTE_EDITOR_HOST_PATTERN = (
    r"^(?:[A-Za-z0-9_](?:[A-Za-z0-9_-]*[A-Za-z0-9_])?"
    r"(?:\.[A-Za-z0-9_](?:[A-Za-z0-9_-]*[A-Za-z0-9_])?)*)?$"
)

# The dashboard's feature-preview switches (Settings > Developer > Feature
# previews) stored under ``dashboard.feature_previews``, by name. Each name is a
# ``mc-preview-<name>`` key in ``website/src/utils/previewFlags.ts`` with its
# hyphens written as underscores (config paths are snake_case); that file keeps
# the browser's copy as a cache of this section, and
# test_feature_previews_config.py pins the two lists equal.
FEATURE_PREVIEW_FLAGS: tuple[str, ...] = (
    # Has server behavior: kiro_crew.apps.browser_sdk.preview_on gates ctx.browser
    # and every permissions.browser verb.
    "app_browser_sdk",
    "artifact_deploy",
    # Has server behavior: dashboard.handlers.computer_use_desktop_agent refuses a new
    # ask while it is off, and its State tells the desktop app whether to offer the panel.
    "ask_kiro_crew",
    # Has server behavior: dashboard.handlers.automations answers GET /api/automations
    # (the read-only Automations tab of Customize) only while it is on.
    "automations",
    # Has server behavior: dashboard.handlers.bot_channels lets a connection's save
    # list no sender (it then hears nobody) only while it is on. The rest is the
    # Bot card's Channels tab (website/src/pages/members/BotChannelsTab.tsx).
    "bot_channels_tab",
    "bot_chat_app_tools",
    # Has server behavior: kiro_crew.channel_host.bot_messaging.preview_on gates bot
    # messaging whole: its server's start, its /v1/crew/bot-messaging routes and its tools.
    "bot_messaging",
    "bridge_approvals",
    "chat_runtime_sharing",
    # Has server behavior: kiro_crew.connected_computers.flag gates enrollment,
    # the connector socket, the chat choice and every start on it.
    "connected_computers",
    "crew_api_data",
    # Has server behavior: kiro_crew.auth.login.endpoints asks the edition for its
    # IAM Identity Center sign-in profiles only while it is on.
    "crew_client",
    "crew_oauth",
    "crew_reply_status",
    # Has server behavior: kiro_crew.dashboard.decision_cards.enabled gates the
    # decision-card routes, the decision_card answer origin, the settle task and
    # every read and write of decision_cards.json.
    "decision_cards",
    "explore",
    # Has server behavior: kiro_crew.suggestions answers GET /api/suggestions with an
    # empty list, and asks no model, while it is on and no message was sent yet.
    "first_run_cards",
    "folder_conductor",
    # Has server behavior: edition_locks.preview_on(crew_api_grant.PREVIEW_NAME) gates an
    # installed App's Crew API grant: making it, its token exchange and every use of its
    # token.
    "installed_app_crew_api",
    # Has server behavior: kiro_crew.acp.kas_engine_subagents.kas_subagents_preview_on
    # mounts the engine's sub-agent tool on a KAS chat's default agent.
    "kas_subagents",
    # Browser-only: a chat link to a local file peeks at the lines around its
    # line reference on hover (website/src/components/markdown/filePeek.tsx).
    "link_peeks",
    # Has server behavior: the base of every native MCP integration. At gateway
    # start, kiro_crew.channel_host.auto_boot runs an events shim for a Bot whose
    # harness has no MCP events; the previews FEATURE_PREVIEW_REQUIRES names run
    # only while it is on.
    "mcp_events",
    # Has server behavior: kiro_crew.pod_host_sign_in lends a pod's bundled KAS
    # engine this host's Crew sign-in (access tokens only) while it is on.
    "pod_host_sign_in",
    "remote_crew_chat",
    # Has server behavior: read once at gateway start and frozen for the process
    # (kiro_crew.edition_locks.freeze_runtime_fabric), so it is a restart field.
    "runtime_fabric",
    "session_environments",
    "session_harness",
    # Has server behavior: kiro_crew.channel_host.boot starts the Slack v2 servers
    # (channel_servers.servers) at gateway start only while it and mcp_events are on.
    "slack_v2",
    "visual_refresh",
    # Has server behavior: kiro_crew.channel_host.app_previews starts the WeCom
    # channel servers (channel_servers.servers) at gateway start only while it and
    # mcp_events are on.
    "wecom_v2",
    # Has server behavior: kiro_crew.widgets_preview gates `widgets` on
    # dashboard_save (schema, tool and save route) and the guide agents read.
    "widgets",
)


#: Mirrors ``edition_locks.RUNTIME_FABRIC``; written out so this config module does not
#: import the edition layer.
RUNTIME_FABRIC_PREVIEW = "runtime_fabric"


@dataclass
class JiraAuthEntry:
    """Connection metadata for one Jira instance (Cloud or Server/DC).

    The API token is NOT stored here — it lives in the protected .env file
    as JIRA_API_TOKEN (same isolation pattern as Slack/Discord/Telegram tokens).
    This dataclass holds only non-sensitive connection metadata.
    """

    host: str = field(
        default="",
        metadata=_meta(
            "Host",
            "Jira instance hostname (e.g. 'myorg.atlassian.net' or "
            "'jira.internal.corp:8443'). Must match the host in the issue URL.",
        ),
    )
    email: str = field(
        default="",
        metadata=_meta(
            "Email",
            "Atlassian account email for Cloud instances (used in Basic auth "
            "header). Leave empty for Server/DC instances that use a PAT.",
        ),
    )
    custom_fields: list[str] | None = field(
        default=None,
        metadata=_meta(
            "Custom fields",
            "Jira custom field ids (e.g. 'customfield_10010') the Issues panel "
            "loads for this host, shown in this order on the issue's Fields tab; "
            "an entry that is not 'customfield_' and digits is ignored with a "
            "warning. Unset loads every custom field of a standard Jira field "
            "type (or story points or Epic Link) that has a value; an empty "
            "list loads none, so Jira is asked only for the "
            "fields the panel showed before. The tab shows each field's id.",
        ),
    )


@dataclass
class LinkPatternRule:
    """One text-to-link rewrite rule for chat transcripts.

    Rendering-only: the dashboard rewrites matching plain text into links at
    display time; stored messages are never modified. The pattern is compiled
    by the BROWSER (JavaScript regex dialect), so the backend validates only
    shape and size, never regex semantics.
    """

    pattern: str = field(
        default="",
        metadata=_meta(
            "Pattern",
            "JavaScript regular expression matched against transcript text "
            "(e.g. '\\\\bPROJ-\\\\d+\\\\b'). A rule that matches the empty string is "
            "ignored.",
        ),
    )
    url: str = field(
        default="",
        metadata=_meta(
            "URL Template",
            "Link target for each match: an absolute http(s) URL in which "
            "'{match}' inserts the matched text, percent-encoded (e.g. "
            "'https://tracker.example.com/browse/{match}'). The renderer "
            "additionally requires the placeholder outside the host and "
            "refuses userinfo.",
        ),
    )


# dashboard.link_patterns -- bounds on operator-supplied transcript link rules.
# The count cap bounds per-message scan work (each rule is one regex pass over
# every rendered markdown block); the length caps bound pathological patterns
# and keep the config API payload small.
LINK_PATTERNS_MAX = 50
LINK_PATTERN_PATTERN_MAX_LEN = 300
LINK_PATTERN_URL_MAX_LEN = 2000


# dashboard.loop_stall_exit_after_secs -- event-loop silence tolerated before
# the gateway dumps all thread stacks and hard-exits. ``None`` is the
# serializable "automatic" sentinel: launch class selects the desktop or
# managed-service default without an unrelated config save pinning either one.
LOOP_STALL_EXIT_AFTER_MIN = 10
LOOP_STALL_EXIT_AFTER_MAX = 300
LOOP_STALL_EXIT_AFTER_DEFAULT = 25
LOOP_STALL_EXIT_AFTER_MANAGED_DEFAULT = 90
_MANAGED_SERVICE_ENV = "KIROCREW_SERVICE_MANAGED"

#: The ``dashboard.verbosity`` levels a writer may store.
VERBOSITY_LEVELS: tuple[str, ...] = ("default", "concise", "answer_only")
#: Retired levels and the level each one now means. ``ultra`` sat between
#: ``concise`` and ``answer_only`` and was folded into the terser neighbour, so a
#: config or an older client that still says ``ultra`` keeps a terse reply style.
LEGACY_VERBOSITY_ALIASES: dict[str, str] = {"ultra": "answer_only"}


#: The ``dashboard.preferred_language`` codes a writer may store, each with the
#: English name the reply rule spells out. The codes are the dashboard's own UI
#: languages (``website/src/i18n/languages.ts``) so the picker can reuse their
#: endonyms; ``""`` (auto) is not listed here and means "the user's language".
PREFERRED_LANGUAGES: dict[str, str] = {
    "en": "English",
    "zh-CN": "Simplified Chinese",
    "hi": "Hindi",
    "es": "Spanish",
    "fr": "French",
    "bn": "Bengali",
    "pt": "Portuguese",
    "ru": "Russian",
    "de": "German",
    "ja": "Japanese",
    "tr": "Turkish",
    "ko": "Korean",
    "it": "Italian",
}


@overload
def normalize_verbosity(raw: str) -> str: ...


@overload
def normalize_verbosity(raw: object) -> object: ...


def normalize_verbosity(raw: object) -> object:
    """Map a retired ``dashboard.verbosity`` level onto its replacement.

    Anything that is not a known alias is returned unchanged, so the existing
    validation (enum check, the UI's own narrowing) still decides what an
    unknown value becomes.
    """
    if isinstance(raw, str):
        return LEGACY_VERBOSITY_ALIASES.get(raw, raw)
    return raw


@dataclass
class DashboardConfig:
    url: str = field(
        default="",
        metadata=_meta(
            "Dashboard URL",
            "Public URL for the dashboard (used in Slack links).",
            restart=True,
        ),
    )
    entry_port: int = field(
        default=0,
        metadata=_meta(
            "Entry Port",
            "Off at 0. From 1024 to 65535: also listen at this port on both loopback "
            "addresses (127.0.0.1 and ::1; the bind address is not configurable), "
            "for a reverse proxy on this computer that forwards callers on other "
            "machines. The port serves the Crew API only, reads no cookie, never "
            "treats a request as a direct local request (it always counts as "
            "forwarded by the proxy) and refuses Owner routes, except the few open to a "
            "credential made with kirocrew grants create-remote. "
            "The proxy must send a Host naming 127.0.0.1, [::1] or localhost; a "
            "request to a Crew API route with any other Host is refused with 400. "
            "A computer with no IPv6 loopback serves 127.0.0.1 alone. An integer that is "
            "neither 0 nor 1024 to 65535, or that equals the gateway's own port or "
            "dashboard.shared_crew.ssm_port while the SSM listener is on, stops the "
            "start of the regular or headless kirocrew gateway (EntryPortError), as "
            "does a port that cannot be bound. The "
            "API-only server (--slack-only) does not check the value: it logs a "
            "warning and starts. "
            'Shared config validation replaces wrong-typed values (8443.5, "abc", '
            "true, null) with 0, so the entry port stays off, and logs "
            "Config: type mismatch at 'dashboard.entry_port': ...; using default. "
            'Legacy numeric handling coerces "8443" and 8443.0 to integer 8443, '
            "so the port opens if it can be bound.",
            restart=True,
        ),
    )
    tailscale: TailscaleConfig = field(
        default_factory=TailscaleConfig,
        metadata=_meta(
            "Tailscale",
            "Reach the dashboard over your tailnet via `tailscale serve`.",
        ),
    )
    shared_crew: SharedCrewConfig = field(
        default_factory=SharedCrewConfig,
        metadata=_meta(
            "Shared Crew",
            "Fair admission, per-person limits and the direct tailnet link for a "
            "shared Crew. Read only while Shared Crew is turned on in Feature "
            "Previews; otherwise every value reads as its default.",
        ),
    )
    restore_sessions: bool = field(
        default=False,
        metadata=_meta(
            "Restore Sessions",
            "Re-open recently active sessions on startup.",
            restart=True,
        ),
    )
    dynamic_dashboard_cards: bool = field(
        default=False,
        metadata=_meta(
            "Automatic session cards",
            "Use the background model to update session-owned HTML cards after activity. "
            "Off by default. One call at a time, at most one per session every two minutes "
            "and 60 per gateway hour. Live status and native decisions work without it.",
        ),
    )
    audit_secret_reads: bool = field(
        default=False,
        metadata=_meta(
            "Audit secret reads",
            "Write a security log row when the gateway reads a vault secret: the secret's "
            "name, the module that read it and the function that asked (unknown when the "
            "read runs on a worker thread with no calling code of its own), never the value. "
            "Repeat reads of one secret by one caller share a row per 10 minutes, which "
            "counts them. Off by default. Takes effect on the next read; no restart (within "
            "30 seconds in the MCP gateway process).",
        ),
    )
    sessionless_internal_calls: str = field(
        default="log",
        metadata=_meta(
            "Session-less internal calls",
            "What the gateway does with an internal call that names no session and comes "
            "from a process it cannot place outside the agent sandbox. 'log' admits it and "
            "writes a security log row (one per caller and path every 10 minutes); "
            "'enforce' refuses it. A caller whose process cannot be identified at all is "
            "refused in both. Stays 'log' until the log shows no Kiro Crew tool of "
            "this shape. Takes effect on the next call; no restart.",
            enum=["log", "enforce"],
        ),
    )
    unattested_session_keys: str = field(
        default="log",
        metadata=_meta(
            "Unattested session-key internal calls",
            "What the gateway does with an internal call over loopback TCP that declares "
            "a session key no transport can prove is the caller's own (no kernel peer "
            "attestation and no valid session token). 'log' (today's behavior) records the "
            "request and answers it as before; 'enforce' refuses it with 403. A blank key "
            "and 'dashboard:ui' are exempt. Stays 'log' until the log shows which callers "
            "would be refused. Takes effect on the next call; no restart.",
            enum=["log", "enforce"],
        ),
    )
    turn_cache_estimate: bool = field(
        default=False,
        metadata=_meta(
            "Estimate cache rebuilds",
            'Mark a reply in its footer as "Cache likely rebuilt" when the backend reports '
            "no cache counts and the turn started after a pause longer than the model keeps "
            "the conversation cached. Backends that report cache counts are unaffected.",
        ),
    )
    crewmate_threads: bool = field(
        default=False,
        metadata=_meta(
            "Reply threads on Bot chat messages",
            "Let any message in a Bot's chat carry its own reply thread, "
            "opened in the side panel while the main chat stays visible. Off by "
            "default: the thread routes answer not-found, no thread frame is sent, "
            "and the dashboard draws no Reply in thread control. Takes effect on "
            "the next request; no restart.",
        ),
    )
    crewmates_in_agent_picker: bool = field(
        default=False,
        metadata=_meta(
            "Bots in the chat agent picker",
            "List Bots in the chat composer's agent picker, beside the agent "
            "templates, so a chat can be switched onto a Bot (and its own "
            "workspace and memory) without opening it from the Crew page. Off by "
            "default: the picker lists templates plus any Bot no listed "
            "template already covers; the default agent stays even when covered, "
            "unless a template shares its name. Takes effect when the dashboard is "
            "reloaded; no gateway restart.",
        ),
    )
    feature_previews: dict = field(
        default_factory=lambda: dict.fromkeys(FEATURE_PREVIEW_DEFAULT_ON, True),
        metadata=_meta(
            "Feature previews",
            (
                "Which unreleased dashboard features are turned on under Settings > "
                "Developer > Feature previews, by name, each true or false. Kept here "
                "so a switch stays as set on every browser, device and dashboard "
                "address of this gateway. A name that is absent reads as off, except "
                "installed_app_crew_api, which reads as on until set false. "
                "The dashboard reads a change on its next read; a preview the "
                "gateway reads at start (bot_messaging, slack_v2, mcp_events, "
                "channel_servers) starts or stops only after a gateway restart."
            ),
            properties={
                name: {
                    "type": "boolean",
                    "default": name in FEATURE_PREVIEW_DEFAULT_ON,
                    "x-meta": (
                        {
                            "label": "Feature preview: Runtime Fabric",
                            "help": (
                                "Many automated sessions share a few Kiro Agent engines, "
                                "with the limits and defaults sized for that. Off "
                                "keeps one process per chat. Takes effect after a "
                                "gateway restart."
                            ),
                            "restart": True,
                        }
                        if name == RUNTIME_FABRIC_PREVIEW
                        else {
                            "label": f"Feature preview: {name}",
                            "help": f"Turn on the '{name}' feature preview.",
                        }
                    ),
                }
                for name in FEATURE_PREVIEW_FLAGS
            },
        ),
    )
    qr_session_until_restart: bool = field(
        default=True,
        metadata=_meta(
            "Phone Sign-In Lasts Until Restart",
            "Keep a phone signed in for as long as this gateway process runs. "
            "The QR code still has to be scanned within its short window; after "
            "that the phone is not signed out for being idle in ordinary use, "
            "and a gateway restart signs it out. The one remaining idle limit is "
            "the refresh credential's own 30-day lifetime, which each visit "
            "renews, so a phone that goes untouched for 30 days re-scans. Turn "
            "this OFF to go back to a timed session that expires on a clock "
            "whether or not the gateway is still running. Either way `kirocrew "
            "logout` ends the session immediately, and the session stays pinned "
            "to the peer it was established from.",
        ),
    )
    qr_session_persist_across_restart: bool = field(
        default=False,
        metadata=_meta(
            "Phone Sign-In Survives A Gateway Restart",
            'REQUIRES BOTH: "Phone Sign-In Lasts Until Restart" must also be ON, '
            "and tailnet identity trust must be configured "
            "(`dashboard.tailscale.trust_identity` with a non-empty "
            "`allowed_logins`). Without either one this setting is ignored and a "
            "warning naming the missing prerequisite is logged. Note the first "
            'requirement is NOT a contradiction: "Lasts Until Restart" is what '
            "issues the renewable credential, and this setting then removes the "
            "restart bound from it -- turning that one OFF instead leaves a "
            "session that expires on a fixed clock, with nothing to renew. "
            "What it does: let a scanned phone stay signed in across gateway "
            "restarts, so one scan lasts until the refresh credential's own "
            "30-day lifetime lapses. OFF by default because a restart is "
            "otherwise a hard sign-out that needs no recorded state. The "
            "identity requirement is not optional bookkeeping: behind "
            "`tailscale serve` every request reaches the gateway from 127.0.0.1, "
            "so without a daemon-verified peer identity the session is a bearer "
            "credential any tailnet peer could replay, and outliving the process "
            "is exactly what makes that matter.",
        ),
    )
    restore_window_minutes: int = field(
        default=30,
        metadata=_meta(
            "Restore Window Minutes",
            "Time window (minutes) for session restoration, and for surfacing "
            "channel conversations in the chat list (0-1440). 0 = no limit. The chat "
            "list takes a change at its next pass; session restoration at the next start.",
        ),
    )
    idle_slot_sweep_days: int = field(
        default=7,
        metadata=_meta(
            "Archive Idle Sessions After Days",
            "When 450 or more sessions are open, archive sessions idle for this many "
            "days to history, hourly, and post a notification. Pinned sessions, app "
            "sessions, the open session, sessions with a running turn, a pending "
            "approval or sub-agents, crew worker sessions and sessions an auto-nudge "
            "loop drives are kept. 0 = never. A change applies at the next hourly pass.",
        ),
    )
    surface_channel_sessions: bool = field(
        default=True,
        metadata=_meta(
            "Show Channel Conversations In Chat List",
            "Show recently active Slack/Discord/Teams (etc.) conversations in the "
            "dashboard's chat list instead of only under History. Uses the same "
            "recency window as session restoration. Turning it off leaves the "
            "conversations already listed until they are closed.",
        ),
    )
    bot_name: str = field(
        default="",
        metadata=_meta(
            "Bot Name",
            "Custom bot display name for the dashboard UI.",
        ),
    )
    avatar: str = field(
        default="",
        metadata=_meta(
            "Avatar",
            "Path to custom avatar image for the dashboard UI.",
        ),
    )
    merge_queued_messages: bool = field(
        default=False,
        metadata=_meta(
            "Merge Queued Messages",
            "Concatenate follow-up messages while the agent is busy instead of queueing them separately.",
        ),
    )
    title_refresh_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Refresh Auto Titles",
            "Re-examine a session's auto-generated title as the conversation "
            "goes on, on the schedule set by title_refresh_every_turns. Off keeps "
            "the first auto title: the only refresh left is one for a title that "
            "began as a bare link, a ticket key or the truncated first message. It "
            "comes after the first turn, or after a later one when the model found "
            "no topic in the first. Takes effect on the next turn; no restart.",
        ),
    )
    title_refresh_every_turns: int = field(
        default=0,
        metadata=_meta(
            "Refresh Auto Title Every N Turns",
            "Re-examine a session's auto-generated title every N user turns "
            "(at turns N, 2N, 3N, ...) from its last ten messages, and rename the "
            "session when the topic has moved. 0 keeps the built-in schedule: "
            "turns 8 and 24 only. Either way, a title that began as a bare link "
            "or ticket key also gets one refresh after the first turn. A value "
            "from 1 to 3 is raised to 4, and the ceiling is 1000. Each refresh is "
            "one background LLM call. Turns are counted over the messages held "
            "for the session. A session reloaded by a gateway restart or "
            "reopened from History holds its latest 500 plus the new ones, and "
            "the cadence continues from the restored count; if the reload keeps "
            "fewer user turns than the latest built-in turn the session had "
            "already reached (the first turn, 8 or 24), the cadence resumes "
            "after that turn instead. Once 10,000 are held, the oldest drop off "
            "as new ones arrive, so refreshes slow down or stop until the next "
            "reload. A title you renamed by hand is never refreshed. Takes "
            "effect on the next turn; no restart.",
        ),
    )
    title_ticket_prefix: bool = field(
        default=False,
        metadata=_meta(
            "Lead Auto Titles With The Ticket Key",
            "When a session's opening message names a ticket, such as PROJ-1234 "
            "or #123, its auto-generated title starts with that key: "
            '"PROJ-1234: Increase regression shards". The first key in the '
            "opening message is used, and the title is unchanged when there is "
            "none. Names like SHA-256 or ISO-8601 have the same shape and are read "
            "as keys too, which is why this is off by default. A title you renamed "
            "by hand is never changed. Takes effect on the next title; no restart.",
        ),
    )
    title_instructions: str = field(
        default="",
        metadata=_meta(
            "Title Instructions",
            "How the auto-generated title of a dashboard chat or a Slack or Telegram conversation "
            'should read, in your own words, for example "Start with the repo name, then a verb". '
            "It replaces only the built-in style (a short title of 3-6 words, no quotes, no "
            "punctuation), for a dashboard chat's first title and every refresh and for a Slack "
            "or Telegram conversation's name. The rules around it stay fixed: the conversation "
            "is never a task, no tools, and SKIP, plus KEEP and the title language for a "
            "dashboard chat. A title longer than 12 words (24 characters in Chinese, Japanese or "
            "Thai; 40 for a Slack or Telegram conversation) or written as a sentence is not used, "
            "and one longer than 80 characters is cut. Empty (default) keeps the built-in style. "
            "Up to 1000 characters; a longer hand-edited value is cut at 1000. A title you "
            "renamed by hand is never changed. Takes effect on the next title; no restart.",
        ),
    )
    upload_max_mb: int = field(
        default=100,
        metadata=_meta(
            "Upload Size Limit (MB)",
            "Largest file, in megabytes, the dashboard accepts from the chat "
            "composer and the Knowledge upload (1-512). The Knowledge upload "
            "is also bounded by knowledge.max_ingest_file_mb. Video keeps its own "
            "512 MB ceiling. A chat upload is held in memory while its type is "
            "checked, so a large value costs gateway memory per upload. Takes "
            "effect on the next upload; no restart.",
        ),
    )
    attachment_sheet_digest: bool = field(
        default=False,
        metadata=_meta(
            "Digest Attached CSV, TSV And Excel Files",
            "When on, a CSV, TSV or Excel file attached in chat is followed in the "
            "prompt by a short digest: column names, an inferred type for each column, "
            "a row count and the first three rows, for each sheet of a workbook (at "
            "most 5). Only the first 256 KiB of a CSV or TSV is read, and a workbook "
            "over 8 MiB is skipped; each prompt shows at most 3 files, 20 columns "
            "each, with cells cut to 40 characters. Off by default: the agent then "
            "gets the path alone. Takes effect on the next message; no restart.",
        ),
    )
    session_create_rate: int = field(
        default=20,
        metadata=_meta(
            "Session Create Rate",
            "Sessions one caller may create per 5 minutes (0-10000). A create past "
            "it waits up to a minute for room, then fails, and a work_dispatch create for an "
            "item on the caller's own work ledger is not counted. 0 turns the window "
            "off. Takes effect on the next create; no restart. Read only with the "
            "runtime_fabric feature preview on; with it off the window is a fixed 20, "
            "every create counts, and a create past it is refused.",
            min=0,
            max=10_000,
        ),
    )
    import_agent_files: bool = field(
        default=False,
        metadata=_meta(
            "Import Agent Definition Files As Bots",
            "When on, the Bot import card also takes one agent definition file "
            "(Markdown with a front matter block, then the prompt): its name, "
            "description and model hint fill the card and its body, at most 4,000 "
            "characters, becomes the Bot's rules. A tool list, hooks and MCP servers "
            "are never carried. Off by default: the file picker does not offer such "
            "a file and one that is sent anyway is refused as before. Takes effect "
            "on the next import; no restart.",
        ),
    )
    mcp_probe_timeout_secs: int = field(
        default=15,
        metadata=_meta(
            "MCP Probe Timeout",
            "Seconds to wait for an MCP server to answer during a probe (5-120). "
            "A server that runs on this computer gets four times as long, up to "
            "120 seconds, because the probe has to start it first.",
        ),
    )
    loop_stall_exit_after_secs: int | None = field(
        default=None,
        metadata=_meta(
            "Loop-stall Hard-exit Budget (secs)",
            "Seconds the gateway's event loop may go silent before it dumps all "
            "thread stacks and exits. Leave unset for the automatic default: "
            "25 seconds for desktop/foreground launches and 90 seconds for a "
            "managed systemd/launchd service, a pod, or a gateway whose own "
            "supervisor sets KIROCREW_SUPERVISED=1. An explicit value overrides the "
            "automatic choice. "
            "Raise it on a host that does heavy subprocess work (long builds, "
            "test suites, many child reaps), which can wedge the loop briefly "
            "without being genuinely dead. Clamped to 10s..300s. The desktop app "
            "waits up to about five minutes before it restarts a silent gateway "
            "(about one minute on a Windows source install).",
            restart=True,
        ),
    )
    chat_entry_cache_max_entries: int = field(
        default=CHAT_ENTRY_CACHE_ENTRIES_DEFAULT,
        metadata=_meta(
            "Chat Entry Cache Max Entries",
            "Maximum number of persisted-message entries the chat save path "
            "memoises. The cache's working set is roughly the number of active "
            "chat slots times their window size, so the right bound is "
            "host-dependent: a gateway with many concurrent slots overflows "
            "this bound while the byte ceiling still has headroom, and the "
            "cache hit rate collapses to zero (every save re-pays redaction). "
            "Raise it on a many-slot host. Clamped to 256..262144. Applies to "
            "the next chat save; no restart needed.",
        ),
    )
    chat_entry_cache_max_bytes: int = field(
        default=CHAT_ENTRY_CACHE_BYTES_DEFAULT,
        metadata=_meta(
            "Chat Entry Cache Max Bytes",
            "Memory ceiling in bytes for the chat save path's persisted-message "
            "entry memo. Evicted alongside the entry-count bound; raise it "
            "together with the entry bound when a many-slot host needs a "
            "larger cache. Clamped to 4 MiB..512 MiB. Applies to the next chat "
            "save; no restart needed.",
        ),
    )
    cautious_boot: bool = field(
        default=True,
        metadata=_meta(
            "Cautious Boot After Crash",
            "When the gateway starts and finds a recent loop-stall crash dump "
            "(under 30 minutes old) from the previous instance, stagger the "
            "startup burst (MCP servers, cron scheduler, app backends) "
            "with short pauses instead of launching "
            "everything at once, so a host still under memory pressure is "
            "not pushed straight back into the same collapse.",
            restart=True,
        ),
    )
    default_memory_mode: str = field(
        default="persistent",
        metadata=_meta(
            "Default Memory Mode",
            "Memory mode for new dashboard chat sessions. 'persistent' reads "
            "and writes memory; 'incognito' reads but does not write; "
            "'temporary' neither reads nor writes. Explicit per-session choices "
            "still win.",
            enum=["persistent", "incognito", "temporary"],
        ),
    )
    default_approval_mode: str = field(
        default=ALL_CHATS_OFF,
        metadata=_meta(
            "All chats mode",
            "The approval mode plain chats you start from the dashboard open on, set in "
            "Settings > Chat > Sessions > Default Approval Mode; 'off' opens them on "
            "Normal. Choosing it changes no open chat; 'Apply to open chats' switched on then puts "
            "every open chat you drive on it, a mode you picked in a chat included. "
            "'normal' asks "
            "before each tool; 'trust_reads' runs read-only tools and read-only shell "
            "commands without asking; 'approve_for_me' lets the engine approve the "
            "calls it judges safe, where the chat can hold it, and is 'normal' "
            "elsewhere; 'trust' runs tools without asking, as picking Trust in the "
            "chat does. Crewmates, channels, schedules and agents keep their own "
            "settings, and the approval-modes policy can hold a chat on 'normal'.",
            enum=list(ALL_CHATS_VALUES),
        ),
    )
    new_chat_crew_mode: bool = field(
        default=False,
        metadata=_meta(
            "Start new chats in conductor mode",
            "Open each new dashboard chat with conductor mode already on. It can "
            "still be turned off before the first message. Applies only where "
            "conductor mode is offered: a Persistent chat on the default agent.",
        ),
    )
    widget_density: str = field(
        default="more",
        metadata=_meta(
            "Widget Density",
            "How aggressively the agent uses inline widgets. "
            "'more' encourages widgets for any visual content; "
            "'less' limits to only when markdown is clearly insufficient.",
            enum=["more", "less"],
        ),
    )
    browser_local_origins: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Local Preview Origins",
            "Loopback origins the browser tool and the side panel's Preview tab may open, "
            "each written host:port with host localhost, 127.0.0.1 or [::1] "
            "(e.g. localhost:5173 for a Vite dev server). For the browser tool only, an "
            "entry may also name a dev host (myapp.test:80) or a private-network IPv4 "
            "address (10.0.0.1:80). The tab is for previewing "
            "your own dev server; the agent never drives it, and an outside address "
            "is answered with 'Open this in your Chrome, or ask Kiro'. Empty (the "
            "default) leaves the browser tool only the loopback and private IPv4 "
            "addresses the owner names in a chat, such as 'open localhost:5173', "
            "for that chat. "
            "The port is required and matched exactly, so one entry opens one dev "
            "server and never the rest of the machine; the gateway's own port is "
            "refused even when listed. Entries in any other shape are dropped; at "
            "most 32 are kept. Edited on Settings -> Browser -> More -> Local "
            "addresses, or by the Preview tab's own Allow button. The agent cannot set this "
            "while its sandbox is on: config.json is read-only inside the sandbox.",
        ),
    )
    verbosity: str = field(
        # A fresh install starts terse. An existing config already carries the
        # key (every full save writes the whole section), so it keeps its level.
        default="answer_only",
        metadata=_meta(
            "Response Verbosity",
            "Controls how terse the agent's prose is. New installs start at "
            "'answer_only'. 'default' is normal length; "
            "'concise' injects brevity guidelines (lead with the answer, cut "
            "filler, keep code/errors verbatim); "
            "'answer_only' drops explanation altogether — the answer alone, drawn "
            "as a picture when it has a shape, in sentences of at most twelve "
            "plain words; detail only when the user asks for it, plus one undo "
            "line for a destructive command and one risk line for anything "
            "touching security, data or spend. At every level security warnings and "
            "irreversible-action confirmations always appear but stay brief, "
            "and ordered multi-step instructions stay complete.",
            enum=list(VERBOSITY_LEVELS),
        ),
    )
    preferred_language: str = field(
        default="",
        metadata=_meta(
            "Preferred Reply Language",
            "Language the agent replies in, as one of the dashboard's language "
            "codes (e.g. 'zh-CN'). Empty (the default) replies in the language "
            "of the user's message. A set language holds even when a message "
            "mixes languages, until the user asks for another one in chat. "
            "Code, commands and identifiers stay as they are, and text written "
            "for other readers (commit messages, PR text, code comments, public "
            "posts) keeps the project's own language. Separate from 'language', "
            "which sets only the dashboard UI.",
            enum=["", *PREFERRED_LANGUAGES],
        ),
    )
    link_previews: bool = field(
        default=False,
        metadata=_meta(
            "Link Previews",
            "Render http(s) links in assistant messages as favicon + page title "
            "instead of a raw URL. Off by default because it is a network "
            "decision, not a display one: this machine fetches every link the "
            "model outputs, so each linked site sees a request from your IP "
            "address. When false the /api/link-meta endpoint fetches nothing and "
            "returns 403.",
        ),
    )
    tail_fork_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Tail-only Fork",
            "When forking, keep only the messages after the chosen point. The "
            "earlier messages are dropped.",
        ),
    )
    fork_inherits_pin: bool = field(
        default=True,
        metadata=_meta(
            "Pin forks of pinned sessions",
            "A fork of a pinned session is pinned too, so it stays beside the "
            "original. When off, forks start unpinned.",
        ),
    )
    auto_open_browser: bool = field(
        default=True,
        metadata=_meta(
            "Auto Open Browser",
            "Open the dashboard URL in the default browser on gateway startup.",
            restart=True,
        ),
    )
    prevent_sleep: bool = field(
        default=False,
        metadata=_meta(
            "Prevent Sleep While Running",
            "Keep this computer awake while the agent is running a task, so a long "
            "task is not interrupted by the machine going to sleep. Off by default. "
            "Uses caffeinate on macOS, systemd-inhibit on Linux, and "
            "SetThreadExecutionState on Windows; on a host with no keep-awake "
            "backend it is a no-op. On some Windows laptops (Modern Standby), "
            "locking the screen can still let it sleep, so keep the screen on "
            "for long tasks.",
        ),
    )
    warm_task_brief: bool = field(
        default=False,
        metadata=_meta(
            "Since You Left Briefs",
            "When you return to a conductor mode chat or a bot thread after 30 minutes "
            "away, post a catch-up brief of its work. Off: a return posts no brief. "
            "Takes effect on the next return; no restart.",
        ),
    )
    quick_send: bool = field(
        default=False,
        metadata=_meta(
            "Quick Send",
            "Click a suggested reply to send it instantly. Shift+Click to select multiple.",
        ),
    )
    model_picker_configured: bool = field(
        default=False,
        metadata=_meta(
            "Model Picker Visibility Saved",
            "Internal marker set after the user saves the interactive model "
            "picker visibility list. It lets the dashboard distinguish a "
            "never-configured picker from one intentionally saved with no "
            "hidden models.",
        ),
    )
    model_picker_hidden_models: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Selectable Models",
            "Model IDs hidden from the interactive chat model picker. Empty shows "
            "every advertised model; 'auto' is always shown. This preference does "
            "not change entitlement, provider model discovery, defaults, role "
            "models, fallback models, bulk switching, or app-specific model lists.",
        ),
    )
    session_grid: bool = field(
        default=False,
        metadata=_meta(
            "Session Grid (Split View)",
            "Opt-in: enable terminal-style split view to run multiple chat sessions side by side.",
        ),
    )
    mcp_app_panel: bool = field(
        default=False,
        metadata=_meta(
            "Open MCP Apps in the side panel",
            "Render interactive MCP Apps (such as Excalidraw diagrams) in the right "
            "side panel instead of inline in the chat bubble. The panel opens "
            "automatically and can be expanded; the chat keeps a compact "
            "placeholder linking to it.",
        ),
    )
    # Off by default because the panel's dismissal marker is keyed by slot and a
    # new session inherits `dashboard.default_project`: with this on, every new
    # chat in a git project opens the panel, which is not the once-per-project
    # nudge the behaviour looks like. That reasoning is the flag's rationale, not
    # something a user reading the setting needs, so it stays out of `help`.
    auto_open_git_panel: bool = field(
        default=False,
        metadata=_meta(
            "Auto-open Git in the side panel",
            "Expand the chat's right side panel to its Git tab each time a session "
            "starts in a project directory that is a git repository. The Git tab "
            "itself is always created either way, so it is one click away.",
        ),
    )
    side_panel_always_open: bool = field(
        default=False,
        metadata=_meta(
            "Keep the side panel open",
            "Open the chat's right side panel in every chat you open, new or "
            "existing, and after a reload. Closing it hides it until you switch "
            "chats. Each chat still remembers its own open or closed panel, and "
            "turning this off brings that back. This setting does not apply on a "
            "phone.",
        ),
    )
    side_panel_pin_summary: bool = field(
        default=False,
        metadata=_meta(
            "Pin Summary in the side panel",
            "Show the session Summary as the first side panel tab, which cannot be "
            "closed, and show it each time the panel opens. A panel opened for "
            "something specific, such as a file, still shows that. Works only "
            "while session summaries are on.",
        ),
    )
    # Off by default: the sessions a live Bot thread dispatched are listed in that
    # Bot's side panel and left out of the person's own session lists
    # (``crew_mode.list_view`` and the dashboard's ``crewModeView``). On lists every
    # Bot's sessions there too, under each Bot's own folder.
    show_bot_sessions_in_list: bool = field(
        default=False,
        metadata=_meta(
            "Show every bot's sessions in Sessions",
            "Sessions your bots open for their work also show on the Sessions "
            "page, each in its bot's folder. While on, no bot's own switch applies.",
        ),
    )
    auto_open_conductor_board: bool = field(
        default=True,
        metadata=_meta(
            "Auto-open the Board in the side panel",
            "Open the right side panel on the Board tab the first time you open a "
            "conductor mode chat. With this off, a conductor mode chat opens like "
            "any other chat: its panel stays closed unless Keep the side panel "
            "open is on, and the Board is still the panel's first tab. Turning "
            "conductor mode on in a chat still opens the Board. This setting "
            "does not apply on a phone.",
        ),
    )
    # Default TRUE: the chip strip shipped unconditionally before this switch
    # existed, so a config that never mentions the key must render exactly what
    # it rendered before.
    session_card_source_links: bool = field(
        default=True,
        metadata=_meta(
            "PR and issue chips on session cards",
            "Show a chip on a session's sidebar card for each pull request, merge "
            "request and issue mentioned anywhere in that session's transcript. "
            "Turning this off reclaims a row per card on the densest surface in "
            "the app, keeps numbers from unrelated work off screen while sharing "
            "it, and stops the periodic credentialed provider calls that keep "
            "those chips' CI and merge status fresh. The in-session Resources and "
            "Changes panels are unaffected.",
        ),
    )
    terminal: dict = field(
        default_factory=lambda: {"enabled": True},
        metadata=_meta(
            "Terminal",
            "Terminal panel configuration. Set enabled=false to hide the CLI panel in the dashboard.",
            # Declared sub-keys become first-class schema entries
            # (dashboard.terminal.<key>) so Settings controls can reference
            # them by configKey and `kirocrew config set` accepts them on a
            # config that has never written one (the CLI's key check consults
            # SCHEMA_REGISTRY - see cli_config._declared_entry). `enabled` needs
            # no declaration for that: it rides on the default_factory below, so
            # it is always in the document that check walks. The field stays a
            # plain dict, so a key added by a future release still round-trips
            # untouched via additionalProperties.
            properties={
                "shell": {
                    "type": "string",
                    "default": "",
                    "x-meta": {
                        "label": "Default shell",
                        "help": (
                            "Shell the built-in terminal launches — an absolute path or a "
                            "command on PATH. Empty = $SHELL on macOS and Linux, Windows "
                            "PowerShell on Windows."
                        ),
                    },
                },
                "max_sessions": {
                    "type": "integer",
                    "default": 12,
                    "x-meta": {
                        "label": "Max terminal sessions",
                        "help": (
                            "Ceiling on concurrent terminal sessions across every chat, "
                            "server-wide. At the ceiling, opening a terminal ends the shell "
                            "that has had no browser attached the longest (at least a "
                            "minute) and posts a notice; with none, the open is refused."
                        ),
                    },
                },
                "orphan_timeout_s": {
                    "type": "integer",
                    "default": 43200,
                    "x-meta": {
                        "label": "Detached terminal timeout (seconds)",
                        "help": (
                            "How long a terminal's shell keeps running with no browser "
                            "attached, for example while your laptop sleeps, before it and "
                            "everything running in it are ended. Default 43200 (12 hours); "
                            "values below 60 count as 60. Run jobs that must outlive this "
                            "inside tmux."
                        ),
                    },
                },
                "cwd": {
                    "type": "string",
                    "default": "",
                    "x-meta": {
                        "label": "Default working directory",
                        "help": (
                            "Directory a terminal opens in when the chat passes no project "
                            "directory of its own. Empty = your home folder."
                        ),
                    },
                },
                "reuse_current": {
                    "type": "boolean",
                    "default": False,
                    "x-meta": {
                        "label": "Reuse the current terminal",
                        "help": (
                            "Run-in-terminal focuses the terminal tab you have "
                            "selected and copies the command, so you can paste it into "
                            "that shell and keep its state (working directory, "
                            "environment, an active login session). With no terminal "
                            "open, it still copies the command for you to paste — it is "
                            "never run for you. Off = a fresh terminal each time."
                        ),
                    },
                },
                # The choices are EXTERNAL_TERMINAL_APPS above, the desktop
                # shell's launch allowlist. Unset by default, and any other
                # value reads as unset where it is used.
                "external_app": {
                    "type": "string",
                    "default": "",
                    "enum": ["", *EXTERNAL_TERMINAL_APPS],
                    "x-meta": {
                        "label": "External terminal app",
                        "help": (
                            "Desktop app only, on the machine running the gateway: adds "
                            '"Open in <your terminal app>" to the Files tab\'s Project '
                            "actions menu, which opens this app in the project directory. "
                            "Empty = no external terminal; the built-in terminal is "
                            "unaffected either way."
                        ),
                    },
                },
                "completion": {
                    "type": "object",
                    "additionalProperties": True,
                    "x-meta": {
                        "label": "Command completion",
                        "help": "The Terminal tab's inline completion popup.",
                    },
                    "properties": {
                        "enabled": {
                            "type": "boolean",
                            "default": True,
                            "x-meta": {
                                "label": "Command completion",
                                "help": (
                                    "Show the completion popup while typing in the "
                                    "Terminal tab. Off = no popup; the shell's own Tab "
                                    "completion still works."
                                ),
                            },
                        },
                        # Left open like `completion` itself: a typed
                        # `additionalProperties` would flatten into a
                        # `commands.*` registry entry, which is not reachable
                        # from the dataclass hierarchy the schema mirrors. The
                        # values are protocol names and a value that is not one
                        # is ignored by `terminal_commands.protocol_for`.
                        "commands": {
                            "type": "object",
                            "additionalProperties": True,
                            "default": {},
                            "x-meta": {
                                "label": "Completion protocol overrides",
                                "help": (
                                    "Re-point an already-allowlisted command at a different "
                                    'completion protocol, e.g. {"docker": "cobra"}. It can '
                                    "only change the protocol of a command the release "
                                    "already knows - it cannot add one, because the "
                                    "allowlist is the set of tools whose probe argv is "
                                    "known to be inert."
                                ),
                            },
                        },
                    },
                },
            },
        ),
    )
    remote_editor: dict = field(
        default_factory=lambda: {"editor": "", "host": ""},
        metadata=_meta(
            "Remote editor",
            "Open a file shown in the side panel in your local editor over your "
            "own SSH session, for a gateway on another machine. Off by default.",
            # Declared like dashboard.terminal.*, so Settings controls reference
            # these by configKey and `kirocrew config set` accepts them. Both
            # values reach a clickable link, so the branding endpoint drops any
            # value outside this enum and pattern before the browser sees it.
            properties={
                "editor": {
                    "type": "string",
                    "default": "",
                    "enum": ["", *REMOTE_EDITOR_IDS],
                    "x-meta": {
                        "label": "Editor",
                        "help": "The local editor to open remote files in. Empty = off.",
                    },
                },
                "host": {
                    "type": "string",
                    "default": "",
                    "maxLength": 253,
                    "pattern": REMOTE_EDITOR_HOST_PATTERN,
                    "x-meta": {
                        "label": "SSH host",
                        "help": (
                            "How your machine reaches the gateway over SSH: a hostname "
                            "or a ~/.ssh/config alias, with no port or path."
                        ),
                    },
                },
            },
        ),
    )
    default_project: str = field(
        default="",
        metadata=_meta(
            "Default Project",
            "Directory path used as the project for new chat tabs. Empty = workspace dir.",
        ),
    )
    # Off while empty. The root is re-validated each time a folder is made under
    # it, so a hand-edited value that names a sensitive or missing directory
    # falls back to the default project instead of being trusted.
    session_folder_root: str = field(
        default="",
        metadata=_meta(
            "New Session Folders",
            "Directory under which each new dashboard chat gets its own freshly "
            "created folder, used as that chat's project directory. The folder is "
            "named by date with a short random suffix and only you can read it. "
            "A chat filed into a folder that has its own project keeps that "
            "project. Empty = off; new chats use the default project.",
        ),
    )
    # A folder ID, not a name or path, so renaming or moving the folder keeps it.
    # Read at each create and ignored when the folder is gone, so a deleted or
    # hand-edited value leaves new chats unfiled instead of refusing them.
    default_session_folder: str = field(
        default="",
        metadata=_meta(
            "Default Sidebar Folder for New Chats",
            "ID of the sidebar folder that new dashboard chats are filed into when "
            "they are started from New without choosing a folder. A chat started in "
            "a specific folder still goes there, and every other create path, such "
            "as apps, crons, channels and agents, keeps its own placement. Empty = "
            "new chats are unfiled.",
        ),
    )
    # Read at each create, so turning it on or off needs no restart.
    new_chat_previous_project: bool = field(
        default=False,
        metadata=_meta(
            "Use the Previous Chat's Working Directory for New Chats",
            "Open a New dashboard chat in the working directory of the chat you last "
            "had open. A folder you pick that is linked to a project keeps its "
            "project. A chat with a Bot, or one an agent, an app, a schedule or a "
            "messaging channel started, lends nothing. A directory that is gone or "
            "cannot be used falls back to where new chats start, with a notice.",
        ),
    )
    theme_mode: str = field(
        default="",
        metadata=_meta(
            "Theme Mode",
            "Dashboard color mode preference: 'dark', 'light', 'system', or "
            "'schedule' (light from theme_schedule_light, dark from "
            "theme_schedule_dark). Empty = unset (frontend falls back to "
            "localStorage or 'system').",
            enum=["", "dark", "light", "system", "schedule"],
        ),
    )
    theme_schedule_light: str = field(
        default="",
        metadata=_meta(
            "Theme Schedule Light",
            "24-hour HH:MM at which the 'schedule' theme mode turns light, read in "
            "the time zone of the device showing the dashboard. Empty = never set "
            "(07:00).",
        ),
    )
    theme_schedule_dark: str = field(
        default="",
        metadata=_meta(
            "Theme Schedule Dark",
            "24-hour HH:MM at which the 'schedule' theme mode turns dark, read in "
            "the time zone of the device showing the dashboard. Empty = never set "
            "(19:00).",
        ),
    )
    sso_login_flags: str = field(
        default="",
        metadata=_meta(
            "SSO Login Flags",
            "Flags passed to the SSO login command by an edition that supplies a "
            "real login handler (DashboardContributor.sso_login_handler). Empty = "
            "the edition default. Inert in the public build (the core /api/sso-login "
            "is a no-op stub); the companion validates the token allowlist when it "
            "uses them.",
        ),
    )
    theme_color: str = field(
        default="",
        metadata=_meta(
            "Theme Color",
            "Dashboard color theme slug (e.g. 'kiro', 'emerald', 'monokai'). "
            "Empty = unset (frontend falls back to localStorage or 'kiro').",
        ),
    )
    instance_label: str = field(
        default="",
        metadata=_meta(
            "Instance Label",
            "A short name for this gateway (e.g. 'pod-a', 'Lab box'), shown in the "
            "browser tab title and favicon and sent as the origin of a session "
            "transferred to another instance. Empty = unset (the tab title and "
            "icon stay as they are and a transfer names the host).",
        ),
    )
    language: str = field(
        default="",
        metadata=_meta(
            "Language",
            "Dashboard UI language as a BCP-47 tag (e.g. 'en', 'zh-CN'). "
            "Empty = auto-detect from the browser's preferred languages, "
            "falling back to English. Persisted here (not only in the browser) "
            "so the choice follows the user across browsers and the desktop app.",
        ),
    )
    recent_tint_count: int = field(
        default=0,
        metadata=_meta(
            "Recent Session Tint Count",
            "Number of most-recently-active sessions to highlight in the sidebar with a "
            "graded accent stripe (0-10; 0 = off).",
        ),
    )
    warm_task_brief_away_minutes: int = field(
        default=WARM_TASK_BRIEF_AWAY_MINUTES_DEFAULT,
        metadata=_meta(
            "Since You Left Away Time (minutes)",
            "Minutes a crewmate thread or Crew Mode chat must be off screen before "
            'coming back to it posts a "Since you left" brief (30-1440). Takes '
            "effect on the next return; no restart.",
        ),
    )
    smart_notification: bool = field(
        default=False,
        metadata=_meta(
            "Smart notification",
            "When it is on, notifications that need nothing from you are no longer "
            "shown, make no sound, banner or push and are not forwarded to a chat app; "
            "the bell lists what waits on you and you answer it there. They are still stored, so "
            "turning it off shows them again. Read at each delivery; no restart.",
        ),
    )
    smart_notification_remote_crews: bool = field(
        default=True,
        metadata=_meta(
            "Smart notification: remote crews",
            "While Smart notification is on, the bell also lists what waits on you on "
            "every connected remote crew, and you answer it there. Each crew "
            "needs its own Smart notification on. No restart.",
        ),
    )
    show_unread_dot: bool = field(
        default=True,
        metadata=_meta(
            "Show Unread Dot on Session Cards",
            "Show the unread dot on a sidebar session card when the agent finished "
            "and you have not read the result. Folder and aggregate unread counts "
            "are not affected.",
        ),
    )
    expand_linked_items: bool = field(
        default=False,
        metadata=_meta(
            "Show Linked Items Expanded",
            "Start each session card with its linked pull requests and issues "
            "shown under it. Pressing the count on a card still folds or opens "
            "that card.",
        ),
    )
    command_bar_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Command Bar Enabled",
            "Open the Command Bar launcher on the quick-search shortcut (Cmd+K or "
            "Ctrl+K). Off opens the search palette instead, which also searches "
            "knowledge, skills and prompts.",
        ),
    )
    # Off by default: focus mode starts off on every page load, as it always has.
    # On, the dashboard opens in focus mode where focus mode is offered (a
    # desktop-size window that is not a touch screen). Read once per page load.
    focus_mode_default: bool = field(
        default=False,
        metadata=_meta(
            "Start in focus mode",
            "Open the dashboard in focus mode, with the top bar and nav rail "
            "hidden until you move the pointer to the window edge. The shortcut "
            "and the top bar button still turn it off until the next reload. "
            "This setting does not apply on a phone or a touch screen.",
        ),
    )
    channels_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Channels Enabled",
            "Show Channels, where several agents work a problem together in one shared "
            "room, in the sidebar and in Search Everywhere. Off by default; off only "
            "hides the sidebar row and the search result, so the channels you made "
            "and the Channels page itself are kept.",
        ),
    )
    schedule_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Schedule Enabled",
            "Show Schedule in the sidebar and in Search Everywhere. Off only hides "
            "the sidebar row and the search result: scheduled jobs still run and the "
            "Schedule page still opens from a link.",
        ),
    )
    bots_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Bots Enabled",
            "Show Bots in the sidebar and in Search Everywhere. Off only hides the "
            "sidebar row and the search result: your Bots keep working and the Bots "
            "page still opens from a link.",
        ),
    )
    # Literal enum rather than FOLDER_SORT_MODES: that constant lives in
    # sections_limits with the other write/load bounds, and this field spells the
    # same list. test_config_patch.py::TestFolderSortRoundTrip::
    # test_the_allowlist_enum_is_the_loader_list_spelled_once pins the two
    # spellings equal.
    folder_sort: str = field(
        default="custom",
        metadata=_meta(
            "Sidebar Folder Order",
            "How the chat sidebar orders session folders: 'custom' keeps the stored "
            "positions (set by dragging a folder or by chat_folder_move), 'name' is an "
            "ASCII-case-insensitive natural order (01. < 02. < 10.; A-Z fold to a-z, "
            "other letters compare as written), 'created' is newest "
            "first. A view preference only -- choosing a mode never rewrites the "
            "stored positions, so switching back to 'custom' restores them exactly. "
            "Read by the sidebar and by chat_folder_tree, which lists folders in the "
            "order the sidebar draws them.",
            enum=["custom", "name", "created"],
        ),
    )
    # Literal enum for the same reason as folder_sort; pinned equal to
    # SESSION_SORT_MODES by test_config_patch.py::TestSessionSortRoundTrip.
    session_sort: str = field(
        default="date-desc",
        metadata=_meta(
            "Sidebar Session Order",
            "How the chat sidebar orders sessions: 'date-desc' / 'date-asc' by last "
            "activity, 'created-desc' / 'created-asc' by creation time, 'name-asc' / "
            "'name-desc' by title, 'manual' in the order the user drags them into, "
            "'active-then-date' with running sessions first and then the rest, "
            "'unread-then-date' with unread sessions first and then the rest, each "
            "part by last activity, newest first. A view preference only; pinned "
            "sessions stay on top and follow the selected sort, keeping their own "
            "drag order only under 'manual'. Stored here (not only in the browser) so "
            "the choice follows the user across browsers and the desktop app.",
            enum=[
                "date-desc",
                "date-asc",
                "created-desc",
                "created-asc",
                "name-asc",
                "name-desc",
                "manual",
                "active-then-date",
                "unread-then-date",
            ],
        ),
    )
    # Default FALSE: unfiled sessions below the folders is the layout every
    # install has drawn. A config that never mentions the key must render it.
    unfiled_sessions_above_folders: bool = field(
        default=False,
        metadata=_meta(
            "Unfiled sessions above folders",
            "Where the chat sidebar draws sessions that are not filed in any folder: "
            "above the folder list when on, below it when off. Applies to the list "
            "view's folder tree and to each board column; flat view draws no folders "
            "and is unaffected. In the list view, dropping a session on the unfiled "
            "area removes it from its folder either way. New sessions start unfiled, "
            "so with many folders turning this on keeps the ones still to sort on "
            "screen instead of below the last folder.",
        ),
    )
    update_nudge: dict = field(
        default_factory=dict,
        metadata=_meta(
            "Update Nudge",
            "Per-version state for the proactive update popup. Written by the "
            "dashboard when the user snoozes or skips a release; a snooze only "
            "suppresses the popup for the version it names, and every skipped "
            "version stays in skipped_versions. Validated as one "
            "atomic record by the PATCH allowlist (dashboard.update_nudge); "
            "no Settings control reads it, so it carries no schema properties.",
        ),
    )
    # Default TRUE: every install has shown these reminders. A config that never
    # mentions the key must keep showing them.
    update_reminders: bool = field(
        default=True,
        metadata=_meta(
            "Remind Me About Updates",
            "Show update reminders in the dashboard and the desktop app: the update "
            "popup, the desktop app's system notification and the update pill in the "
            "top bar. Off hides all three; Settings > About still shows that an update "
            "exists and every update action. An update the install requires (it is "
            "below the minimum version) is shown either way.",
        ),
    )
    note_feedback: bool = field(
        default=False,
        metadata=_meta(
            "Let me choose how bots notify me",
            "Offer Alert me, Show quietly and Hide on most notifications from your bots. When "
            "you choose the same one twice in a row, it applies to notifications like this "
            "from then on.",
        ),
    )
    translucent_panels: str = field(
        default="",
        metadata=_meta(
            "Translucent Panels",
            "Show the top bar, the tab bar, the message box, the suggestion chips and "
            "the search fields as frosted glass over the content that scrolls under "
            "them (the Liquid Glass primitive): 'on', or 'off' for solid cards. "
            "Empty = never chosen on this workspace (the browser's own stored choice "
            "holds, as before the setting was server-backed). Stored here like the "
            "theme mode, not only in the browser, so the choice follows the user "
            "across ports, browsers and the desktop app; the browser keeps a copy "
            "only so the first paint already matches.",
            enum=["", "on", "off"],
        ),
    )
    onboarded: bool = field(
        default=False,
        metadata=_meta(
            "Onboarded",
            "Whether the user has completed the dashboard onboarding flow. "
            "When true, the 'Choose your look' modal is skipped on first load.",
        ),
    )
    import_onboarded: bool = field(
        default=False,
        metadata=_meta(
            "Import Onboarded",
            "Whether the user has completed or skipped foreign-agent import onboarding.",
        ),
    )
    privacy_acked: bool = field(
        default=False,
        metadata=_meta(
            "Privacy Acknowledged",
            "Legacy marker from builds that showed a first-run privacy screen. It "
            "still loads but decides nothing: the heartbeat and metrics wait for no "
            "acknowledgement. telemetry.enabled stops metric recording; "
            "telemetry.beacon_enabled stops the heartbeat; kirocrew telemetry "
            "disable or DO_NOT_TRACK=1 stops both.",
        ),
    )
    privacy_ack_version: int = field(
        default=0,
        metadata=_meta(
            "Privacy Notice Version Acknowledged",
            "Legacy marker: the privacy notice version an older build's privacy "
            "screen recorded (0 = none). It gates nothing that is sent. Its one use: "
            "at or above the current notice version, the one-line start-up notice "
            "about local metric recording is not printed.",
        ),
    )
    kiro_telemetry_ack_version: int = field(
        default=0,
        metadata=_meta(
            "Kiro Telemetry Notice Version Acknowledged",
            "Legacy marker: the privacy notice version an older build recorded "
            "while its text named the built-in Kiro telemetry destination "
            "(0 = none). It still loads but decides nothing: it does not enable or "
            "block export to Kiro.",
        ),
    )
    crewmates_onboarded: bool = field(
        default=False,
        metadata=_meta(
            "Bots Onboarded",
            "Whether the user has finished or dismissed the first-run Meet Bots "
            "flow (the four-step introduction that creates the first Bot). "
            "Server-backed like the other first-run flags so a second machine does "
            "not replay it. Also set when the flow is re-run from the Bots page.",
        ),
    )
    user_role: str = field(
        default="",
        metadata=_meta(
            "User Role",
            "The user's professional background, collected during onboarding "
            "(developer, designer, product-manager, data-ml, it-ops, other). "
            "Injected into the agent prompt so responses match the user's "
            "domain vocabulary. Empty = unspecified.",
        ),
    )
    user_role_other: str = field(
        default="",
        metadata=_meta(
            "User Role (Custom)",
            "Free-text role the user typed when they picked 'other' during "
            "onboarding (e.g. 'solutions architect'). Consulted ONLY while "
            "user_role == 'other'; quoted verbatim into the agent prompt. "
            "Retained (not cleared) when another role is picked, so it is "
            "inert rather than contradictory and survives switching back. "
            "Empty = 'other' contributes nothing.",
        ),
    )
    user_technical_level: str = field(
        default="",
        metadata=_meta(
            "User Technical Level",
            "How technical the user is (codes, somewhat-technical, non-technical), "
            "collected during onboarding. Injected into the agent prompt to "
            "calibrate explanation depth. Empty = unspecified.",
        ),
    )
    tips_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Tips Enabled",
            "Show feature tip cards while the agent is thinking.",
        ),
    )
    feature_videos_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Feature Videos Enabled",
            "Show short feature-intro clips for features this install has not used "
            "yet. Instance-wide kill switch.",
        ),
    )
    feature_videos_cache_max_mb: float = field(
        default=500.0,
        metadata=_meta(
            "Feature Videos Cache Size (MB)",
            "Disk budget for downloaded clips. Whole release folders are evicted "
            "oldest-first to fit; the running release is never evicted. 0 = no cap.",
        ),
    )
    milestones_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Milestones Enabled",
            "Show the milestones indicator, panel, new-chat feature cards and quiet "
            "notices. Off hides them; counting continues, so turning it back on shows "
            "true progress.",
        ),
    )
    folder_suggestions_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Folder Suggestions Enabled",
            "Offer to file a newly-titled, unfiled chat session into a matching folder.",
        ),
    )
    folder_suggestions_auto_apply: bool = field(
        default=False,
        metadata=_meta(
            "Folder Suggestions Auto Apply",
            "While folder suggestions are on, file the session into the suggested "
            "folder instead of asking first; the card then says where it went, with "
            "an undo. Ignored while folder suggestions are off.",
        ),
    )
    project_tags_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Project Tags Enabled",
            "Tag a new chat session with the last folder name of its project path, "
            "such as my-app. Off creates and adds no project tag; tags already on a "
            "session stay.",
        ),
    )
    topic_tags_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Topic Tags Enabled",
            "Ask the background model for up to two topic tags from a new chat "
            "session's first message. A session never gets more than three tags "
            "this way. Off by default because each new session costs one model call.",
        ),
    )
    tips_cadence_hours: float = field(
        default=6.0,
        metadata=_meta(
            "Tips Cadence Hours",
            "Minimum hours between showing a new tip.",
        ),
    )
    tips_snooze_hours: float = field(
        default=48.0,
        metadata=_meta(
            "Tips Snooze Hours",
            "Hours before a snoozed tip becomes eligible again.",
        ),
    )
    tips_recency_decay: float = field(
        default=0.6,
        metadata=_meta(
            "Tips Recency Decay",
            "Decay factor for weighted-random selection (0-1). Lower = stronger bias to newer tips. "
            "The rotation (Rotate Tips) does not use it, except to choose among tips a context matched.",
        ),
    )
    tips_model: str = field(
        default="auto",
        metadata=_meta(
            "Tips Model",
            'Model ID for tips generation. Defaults to "auto" so it inherits the '
            "account's governed model; a hardcoded id can be rejected on accounts "
            "or partitions that do not serve it.",
        ),
    )
    tips_explore_ratio: float = field(
        default=0.2,
        metadata=_meta(
            "Tips Explore Ratio",
            "Probability of picking a random catalog tip instead of personalized (0-1). Higher = more general discovery. "
            "The rotation (Rotate Tips) does not use it; it applies to installs that keep the random pick.",
        ),
    )
    tips_contextual: bool = field(
        default=False,
        metadata=_meta(
            "Contextual Tips",
            "Pick the feature tip from what you just did instead of at random. "
            "Never reads your messages. No effect while tips are off.",
        ),
    )
    tips_generated: bool = field(
        default=False,
        metadata=_meta(
            "Model-written Tips",
            "Adds tips the model writes from your recent activity. Each batch of new "
            "tips costs one background model call. No effect while tips are off.",
        ),
    )
    tips_rotation: bool = field(
        default=True,
        metadata=_meta(
            "Rotate Tips",
            "Show each tip at most twice while another tip is eligible, then move "
            "to tips you have not seen. One install in five, chosen by a fixed hash "
            "of its install id, keeps the random pick even with this on, so the "
            "change can be measured, and so does an install with no install id. "
            "Off picks tips at random for everyone. No effect while tips are off.",
        ),
    )
    github_hosts: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "GitHub Enterprise Hosts",
            "Exact hostnames of GitHub Enterprise Server instances that gh-backed "
            "features may reach: the Changes and Issues panels and session source "
            "links. "
            "Empty = github.com only (deny-by-default): a pull-request or issue "
            "URL on any other host is only sent to the gh CLI if its host is an "
            "exact member of this list. Suffixes, wildcards and ports are not "
            "accepted (gh cannot address a host on a non-default port). "
            "Each listed host authenticates only from its own `gh auth login "
            "--hostname <host>` entry; the github.com token is never sent to it. "
            "A host that is also listed in gitlab_hosts or jira_hosts is refused. "
            "An app's own gh commands (permissions.githubCli) reach a GitHub "
            "Enterprise host only when it is listed here as well.",
        ),
    )
    gitlab_hosts: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Self-Hosted GitLab Hosts",
            "Exact hostnames (optionally host:port) of self-managed GitLab "
            "instances that glab-backed features may reach: the Changes panel, "
            "session source links, the monitor's merge-request path and Issue "
            "Radar. "
            "Empty = gitlab.com only (deny-by-default): a merge-request URL is "
            "only sent to the glab CLI if its host is an exact member of this "
            "list, so a pasted link cannot aim the credential-bearing CLI at an "
            "arbitrary or internal host. Suffixes and wildcards are not matched. "
            "An instance served under a relative URL root lists it after the "
            "host (gitlab.example.com/gitlab); Issue Radar does not use such an "
            "entry. "
            "Adding an entry authorizes the local glab CLI, with its token, to "
            "reach that host, including hosts only resolvable on your network.",
        ),
    )
    jira_hosts: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Self-Hosted Jira Hosts",
            "Exact hostnames (optionally host:port) of self-managed Jira or "
            "Jira Data Center instances whose issue URLs the Issues panel may "
            "recognize. Atlassian Cloud instances (*.atlassian.net) are always "
            "accepted without listing. Empty = Cloud-only (deny-by-default): a "
            "Jira issue URL is only recognized if its host matches an entry "
            "here. Suffixes and wildcards are not matched.",
        ),
    )
    bitbucket_server_hosts: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Bitbucket Server Hosts",
            "Exact hostnames (optionally host:port) of Bitbucket Server or "
            "Bitbucket Data Center instances whose pull-request URLs the "
            "Changes panel and session source links may read, read-only, over "
            "the instance's REST API. Empty = none (deny-by-default): a "
            "/projects/KEY/repos/SLUG/pull-requests/N URL is only fetched when "
            "its host is an exact member of this list. Suffixes and wildcards "
            "are not matched, and bitbucket.org is never a Bitbucket Server "
            "host. A host that is also listed in gitlab_hosts, jira_hosts or "
            "github_hosts is refused. The gateway sends an HTTP access token "
            "only to the listed host it belongs to: the vault secret "
            "BITBUCKET_SERVER_TOKEN serves a single listed host, and "
            "BITBUCKET_SERVER_TOKEN_<HEX> (the host's hex encoding, as the "
            "panel's setup message names it) serves one host of several. "
            "Without a token the read is anonymous.",
        ),
    )
    gerrit_hosts: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Gerrit Hosts",
            "Exact hostnames (optionally host:port) of Gerrit Code Review "
            "instances whose change URLs the Changes panel and session source "
            "links may read, read-only, over the instance's REST API. Empty = "
            "none (deny-by-default): a /c/<project>/+/<number> URL is only "
            "fetched when its host is an exact member of this list. Suffixes "
            "and wildcards are not matched. A host that is also listed in "
            "gitlab_hosts, jira_hosts, github_hosts or bitbucket_server_hosts "
            "is refused. Gerrit refuses anonymous REST reads on most instances, "
            "so the gateway authenticates with the HTTP credential of the "
            "listed host only: the vault secret GERRIT_HTTP_CREDENTIAL, holding "
            "<username>:<HTTP password> as generated under the Gerrit account's "
            "HTTP Credentials settings, serves a single listed host, and "
            "GERRIT_HTTP_CREDENTIAL_<HEX> (the host's hex encoding) serves one "
            "host of several. Settings > Secrets offers one labelled row per "
            "listed host, so the name is never typed by hand.",
        ),
    )
    jira_auth: list[JiraAuthEntry] = field(
        default_factory=list,
        metadata=_meta(
            "Jira Authentication",
            "Per-host credentials for the Jira REST API so the Issues panel "
            "can fetch issue details inline. Each entry pairs a host with an "
            "API token. Atlassian Cloud (*.atlassian.net) uses email + API "
            "token (Basic auth); Jira Server/Data Center uses a Personal "
            "Access Token (Bearer). When no entry matches the issue host, the "
            "panel falls back to the link-out 'Open in Jira' behavior.",
        ),
    )
    link_patterns: list[LinkPatternRule] = field(
        default_factory=list,
        metadata=_meta(
            "Transcript Link Patterns",
            "Rewrite matching plain text in chat transcripts into clickable "
            "links at display time (e.g. ticket ids like PROJ-123 to your "
            "tracker). Each rule pairs a JavaScript regex with an absolute "
            "http(s) URL template in which '{match}' inserts the matched "
            "text, percent-encoded. Rendering-only: stored messages never change. Text "
            "inside code blocks, existing links, and raw HTML is not rewritten; "
            "an inline code span whose whole text matches becomes a link chip.",
        ),
    )
    session_favorites: list[SessionFavorite] = field(
        default_factory=list,
        metadata=_meta(
            "Favorite Sessions",
            "Saved ways to start a chat, listed under New chat with favorite in the "
            "Sessions create menu: an agent template or Bot, a model, a reasoning "
            "effort and a memory mode. At most %d; the order is the menu order."
            % SESSION_FAVORITES_MAX,
        ),
    )
