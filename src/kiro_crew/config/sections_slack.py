"""The ``slack`` section, its per-channel records, and the channel activation modes.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from kiro_crew.config.fields import _meta
from kiro_crew.config.sections_defaults import SectionReader

#: Longest stored value for any ``slack.code_channel_defaults`` string. A folder
#: path, agent name or model id is far shorter; the cap keeps a hand-edited
#: config.json from carrying an unbounded string into every code-channel session.
CODE_CHANNEL_DEFAULT_MAX = 256

#: ``slack.code_channel_defaults.approval_mode`` values. ``ask`` is the default
#: and today's behaviour (every tool call asks), so it is stored as unset;
#: ``trust_reads`` and ``trust`` are the dashboard approval picker's Reads and
#: Trust. ``yolo`` is absent on purpose: it is process-global, never a property
#: of one session.
CODE_CHANNEL_APPROVAL_ASK = "ask"
CODE_CHANNEL_APPROVAL_MODES = (CODE_CHANNEL_APPROVAL_ASK, "trust_reads", "trust")

#: ``slack.transport`` values. ``socket`` is the Crew's own app over Socket Mode;
#: ``relay`` is the Kiro relay's shared app, reached over the host connection.
SLACK_TRANSPORT_SOCKET = "socket"
SLACK_TRANSPORT_RELAY = "relay"
SLACK_TRANSPORTS = (SLACK_TRANSPORT_SOCKET, SLACK_TRANSPORT_RELAY)


@dataclass
class CodeChannelDefaultsConfig:
    """What a new Slack code-channel session starts with.

    Every field is optional: ``None`` means "no default here, fall through to the
    next source". Resolution for a new code-channel session (implemented once, in
    :func:`kiro_crew.slack.features.resolve_code_channel_session`):

    * agent / model / effort: the explicit value here, else the folder's own
      ``default_agent``, else the agent Slack already uses; with ``conductor_mode``
      on (where conductor mode is offered) the agent is the conductor mode agent;
    * project: the folder's ``project_dir``, else the project bound to the thread
      the channel was opened from, else none.
    """

    folder: str | None = field(
        default=None,
        metadata=_meta(
            "Default Folder",
            "Sidebar folder (id, or a 'Parent/Child' path) new code-channel "
            "sessions are filed in. The session inherits that folder's project "
            "directory, default agent and steering. A folder deleted after it was "
            "chosen is ignored: sessions are then unfiled and the other defaults "
            "still apply.",
            tags=["slack"],
        ),
    )
    agent: str | None = field(
        default=None,
        metadata=_meta(
            "Default Agent",
            "Agent new code-channel sessions run. Wins over the folder's default "
            "agent. Empty uses the folder's agent, else the agent Slack already uses.",
            tags=["slack"],
        ),
    )
    model: str | None = field(
        default=None,
        metadata=_meta(
            "Default Model",
            "Model id new code-channel sessions start on (as listed by the model "
            "picker). Empty keeps the agent's own model.",
            tags=["slack"],
        ),
    )
    reasoning_effort: str | None = field(
        default=None,
        metadata=_meta(
            "Default Reasoning Effort",
            "Reasoning effort new code-channel sessions start with: low, medium, "
            "high, xhigh or max. Empty keeps the agent's own effort. Ignored on "
            "models that do not support effort.",
            tags=["slack"],
        ),
    )
    approval_mode: str | None = field(
        default=None,
        metadata=_meta(
            "Default Approval Mode",
            "Tool approval mode new code-channel sessions start in: ask (the "
            "default: look-ups such as file reads, web searches and read-only shell "
            "commands run on their own, everything else asks), trust_reads (also "
            "searches of memory, past chats, skills and the knowledge library) or "
            "trust (every tool runs without asking). Trust lets anyone allowed to "
            "talk to the bot in the channel drive an agent whose tools run unprompted, "
            "and sessions it spawns inherit that. The mode can still be changed on "
            "the session afterwards.",
            enum=list(CODE_CHANNEL_APPROVAL_MODES),
            tags=["slack"],
        ),
    )
    conductor_mode: bool | None = field(
        default=None,
        metadata=_meta(
            "Conductor Mode For New Code Channels (Earlier Key)",
            "The earlier key of Always use conductor mode, which covered new code "
            "channels only. Read only while slack.conductor_mode is unset, so an "
            "install that turned it on keeps conductor mode for new code channels; "
            "it never opens a Slack thread as a Conductor thread. Set "
            "slack.conductor_mode instead. Off when unset; a missing or malformed "
            "value reads as off.",
            tags=["slack"],
            deprecated=True,
        ),
    )


def is_slack_user_id(value: object) -> bool:
    """A Slack member id: ``U`` or ``W`` then 1 to 19 upper-case letters or digits.

    Validated by ``USER_ID_RE``, the pattern the messaging schemas use. A bot id
    (``B...``) and a workspace id (``T...``) never match.
    """
    # Here, not at the top: a module-level name would be a facade owner name the
    # config.sections facade must bind, and not the kiro_crew.validation facade
    # either, which imports config.sections, which imports this module.
    from kiro_crew.validation_parts.input_bounds import USER_ID_RE

    return isinstance(value, str) and USER_ID_RE.fullmatch(value) is not None


def shared_user_ids(raw: object) -> list[str]:
    """``slack.shared_access.user_ids`` as stored ids: trimmed, well-formed, deduped.

    A non-list reads as empty and a malformed entry is dropped, so a hand edit can
    never admit an id the gateway would not have accepted.
    """
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        value = item.strip() if isinstance(item, str) else ""
        if is_slack_user_id(value) and value not in out:
            out.append(value)
    return out


#: How much a listed shared user may do without the owner. ``owner``: under the
#: owner's approval mode (auto, ``!yolo``). ``prompt``: every tool call asks, and the
#: shared user answers. ``chat``: no tools.
SHARED_TRUST_OWNER = "owner"
SHARED_TRUST_PROMPT = "prompt"
SHARED_TRUST_CHAT = "chat"
SHARED_TRUST_LEVELS = (SHARED_TRUST_OWNER, SHARED_TRUST_PROMPT, SHARED_TRUST_CHAT)
#: The fail-safe level: what a missing or unreadable setting reads as.
DEFAULT_SHARED_TRUST = SHARED_TRUST_PROMPT


def shared_trust_level(raw: object) -> str | None:
    """*raw* as a trust level, or ``None`` when it names none."""
    value = raw.strip() if isinstance(raw, str) else ""
    return value if value in SHARED_TRUST_LEVELS else None


def shared_trust_by_user(raw: object) -> dict[str, str]:
    """``slack.shared_access.trust_by_user`` as stored: well-formed ids, valid levels.

    A non-object reads as empty. A bad id is dropped. A bad level reads as the
    fail-safe ``prompt`` rather than being dropped, so a typo in one person's
    entry never falls back to a wider default.
    """
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for key, level in raw.items():
        user = key.strip() if isinstance(key, str) else ""
        if is_slack_user_id(user):
            out[user] = shared_trust_level(level) or DEFAULT_SHARED_TRUST
    return out


def shared_trust_problems(raw: object) -> list[str]:
    """What is wrong with a stored ``slack.shared_access`` section's trust keys, one line each."""
    if not isinstance(raw, dict):
        return []
    allowed = ", ".join(SHARED_TRUST_LEVELS)
    out: list[str] = []
    if "trust" in raw and shared_trust_level(raw["trust"]) is None:
        out.append(
            f"slack.shared_access.trust is {raw['trust']!r}, not one of {allowed}; "
            f"reading it as {DEFAULT_SHARED_TRUST!r}"
        )
    by_user = raw.get("trust_by_user")
    if by_user is not None and not isinstance(by_user, dict):
        out.append("slack.shared_access.trust_by_user must map a Slack member id to a level")
    elif isinstance(by_user, dict):
        for key, level in by_user.items():
            user = key.strip() if isinstance(key, str) else ""
            if not is_slack_user_id(user):
                out.append(
                    f"slack.shared_access.trust_by_user has {key!r}, which is not a Slack "
                    "member id (U... or W...); ignoring it"
                )
            elif user not in shared_user_ids(raw.get("user_ids")):
                out.append(
                    f"slack.shared_access.trust_by_user has {user}, which is not on "
                    "slack.shared_access.user_ids; it does nothing"
                )
            elif shared_trust_level(level) is None:
                out.append(
                    f"slack.shared_access.trust_by_user[{user}] is {level!r}, not one of "
                    f"{allowed}; reading it as {DEFAULT_SHARED_TRUST!r}"
                )
    return out


@dataclass
class SlackSharedAccessConfig:
    """The owner's opt-in to let named Slack users drive this Crew as the owner.

    Read on every Slack event, so a removal or a switch-off applies to the next one.
    Separate from ``allowed_users``, which stays inert: turning this on never admits
    a stale allowlist entry.
    """

    enabled: bool = field(
        default=False,
        metadata=_meta(
            "Share Slack Access",
            "Let the Slack users listed in user_ids use this Crew's Slack bot. They act "
            "as you: with your files, git and cloud credentials and connected tools. "
            "Off by default; applies to the next Slack event.",
            tags=["slack"],
        ),
    )
    user_ids: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Shared Slack Users",
            "Slack member IDs (U... or W...) allowed to use the bot while shared access "
            "is on. The owner's own ID is never shared. By default a listed ID is used "
            "as written: Slack is not asked whether it is a bot, deactivated or in "
            "another workspace (see verify_with_slack).",
            tags=["slack"],
        ),
    )
    verify_with_slack: bool = field(
        default=False,
        metadata=_meta(
            "Verify Shared Users With Slack",
            "Check each listed ID with Slack before it is used: same workspace as the "
            "bot, a person, not deactivated. Needs the users:read bot scope. Off by "
            "default: you keep the list right yourself.",
            tags=["slack"],
        ),
    )
    trust: str = field(
        default=DEFAULT_SHARED_TRUST,
        metadata=_meta(
            "Shared User Trust",
            "What a listed user's tool calls may do without you. prompt (default): a tool "
            "call that asks in Slack asks them, even under auto or !yolo; their own !trust "
            "covers their own thread, and a linked chat or code channel keeps its own "
            "approval settings. owner: they run under your approval mode, so auto and "
            "!yolo cover them. chat: no tools.",
            tags=["slack"],
        ),
    )
    trust_by_user: dict[str, str] = field(
        default_factory=dict,
        metadata=_meta(
            "Shared User Trust Overrides",
            "Slack member ID to owner, prompt or chat, for a listed user who should not get "
            "the trust default.",
            tags=["slack"],
        ),
    )


@dataclass
class SlackConfig:
    allowed_users: list[dict] = field(
        default_factory=list,
        metadata=_meta(
            "Allowed Users",
            "Ignored for access: Slack is owner-only, so only the owner can interact. "
            "A name here is only a display-name fallback. Each entry: {slack_id, name}.",
        ),
    )
    tracking_channels: list[dict] = field(
        default_factory=list,
        metadata=_meta(
            "Tracking Channels",
            "Slack channels to monitor. Each entry: {channel_id, name}.",
        ),
    )
    open_channels: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Open Channels",
            "Ignored for access: open channels are disabled (Slack is owner-only).",
        ),
    )
    command: str = field(
        default="kirocrew",
        metadata=_meta(
            "Command",
            "Slash command name shown in Slack help. The gateway also answers "
            "/kirocrew and any /kirocrew-<alias> the app registers.",
            # Live: Slack routes only commands the app MANIFEST registers, and the
            # gateway answers every manifest-shaped name (``/kirocrew`` and
            # ``/kirocrew-<alias>``) whatever this says. This adds a custom name
            # and is the name help text shows; the Slack applier refreshes it.
        ),
    )
    setup_guide_url: str = field(
        default="",
        metadata=_meta(
            "Setup Guide URL",
            "Your organization's own Slack setup guide (for example, how to get a "
            "workspace you may install apps in). The Slack setup wizard links it on "
            "its first step. https:// only; any other value is ignored. Empty = no link.",
            tags=["slack"],
        ),
    )
    forward_to_agent_callback: str = field(
        default="",
        metadata=_meta(
            "Forward to Agent Callback",
            "Callback ID for the 'Forward to Agent' message shortcut. "
            "Must match the callback_id configured in your Slack app manifest. "
            "Leave empty to disable the feature.",
            tags=["slack"],
        ),
    )
    trusted_bot_ids: set[str] = field(
        default_factory=set,
        metadata=_meta(
            "Trusted Bot IDs",
            "Bot IDs allowed to bypass the bot filter for multi-node mesh communication. "
            "The gateway's own bot ID is never trusted, even if listed "
            "(it would reply to itself in a loop).",
            tags=["slack"],
        ),
    )
    trusted_bot_turn_limit: int = field(
        default=200,
        metadata=_meta(
            "Trusted Bot Turn Limit",
            "Maximum consecutive turns a thread may run on trusted-bot messages "
            "before a human message is required (loop guard for mutually trusted "
            "gateways). A message from an allowed human resets the count. "
            "Minimum 1; values below 1 are treated as 1. On a Bot connected to Slack "
            "through a channel server, the same limit bounds the turns in a row a "
            "thread takes from bots heard only through * in allow_senders. The first "
            "bot post refused at the limit posts one line in the thread saying so, and "
            "on a channel server also sends a dashboard notification.",
            tags=["slack"],
        ),
    )
    allowed_enterprise_ids: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Allowed Enterprise IDs",
            "Slack Enterprise Grid org IDs to allow. Empty list allows all orgs (default-open).",
            tags=["slack"],
        ),
    )
    reactions: dict[str, str | None] = field(
        default_factory=dict,
        metadata=_meta(
            "Reactions",
            "Override the status reaction emojis. Valid keys: queued (the ack shown while a turn "
            "runs where Slack shows no native thread status; removed when the reply lands) and "
            "error (a failed turn). Set a value to null to suppress it. Keys of the retired "
            "per-phase trail (thinking, coding, browsing, tool, done) are accepted and ignored.",
            tags=["slack"],
        ),
    )
    reactions_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Reactions Enabled",
            "Ack a Slack message with a reaction while it is being answered (where Slack shows "
            "no native thread status) and mark a failed turn with the error reaction.",
            tags=["slack"],
        ),
    )
    show_thinking: bool = field(
        default=True,
        metadata=_meta(
            "Show Thinking",
            "Post the model's thinking/reasoning as a thread reply in Slack. "
            "Disable to keep responses concise.",
            tags=["slack"],
        ),
    )
    show_timing_footer: bool = field(
        default=True,
        metadata=_meta(
            "Show Timing Footer",
            'Post the "Finished in … · ctx …%" line after each reply. Turn it off for a '
            "cleaner chat; choice buttons and the Link to Dashboard button still post.",
            tags=["slack"],
        ),
    )
    transport: str = field(
        default=SLACK_TRANSPORT_SOCKET,
        metadata=_meta(
            "Slack Transport",
            "How Slack reaches this Crew. socket (default): the Crew's own Slack app, "
            "over Socket Mode, with its own app and bot tokens. relay: a Shared Crew on "
            "the Kiro relay gets channel messages, mentions and button clicks from the "
            "relay's shared Slack app and answers through it, with no Slack token; the "
            "owner and slack.shared_access users still decide who may drive it. Files, "
            "modals, the Home tab, direct messages and slash commands are off in relay "
            "mode.",
            enum=list(SLACK_TRANSPORTS),
            restart=True,
            tags=["slack"],
        ),
    )
    dm_single_session: bool = field(
        default=False,
        metadata=_meta(
            "DM Single Session",
            "Treat each 1:1 DM as one continuous conversation instead of starting "
            "a new session per top-level message: every message in the DM, "
            "threaded replies included, joins one slack:<channel_id> session. A "
            "top-level message is answered at channel root; a threaded reply is "
            "still answered in its thread. Applies only when "
            "messaging.use_transport is true and the channel is not in review "
            "mode. Group channels and group DMs are unaffected. Off by default: "
            "turning it on routes the next DM to a different session than the "
            "previous one.",
            tags=["slack"],
        ),
    )
    home_tab_builtin: bool = field(
        default=True,
        metadata=_meta(
            "Built-in Home Tab",
            "Publish the Kiro Crew status page to the bot's Slack Home tab each "
            "time an allowed user opens it. Turn it off to keep a Home view you "
            "publish yourself with the same bot: the tab then stays as you "
            "published it. Read at each open, so a change needs no restart.",
            tags=["slack"],
        ),
    )
    home_tab_sessions_per_kind: int = field(
        default=5,
        metadata=_meta(
            "Home Tab Sessions Per Kind",
            "Max sessions shown per category (main chat / task runner) in the Slack Home Tab.",
            tags=["slack"],
        ),
    )
    sessions_limit: int = field(
        default=10,
        metadata=_meta(
            "Sessions List Length",
            "Max sessions listed by the Slack 'sessions' DM keyword and the "
            "'sessions' slash command. Raise it on an install with many "
            "background sessions, where the ones worth resuming are pushed past "
            "the end of the list.",
            tags=["slack"],
        ),
    )
    use_tunnel_url: bool = field(
        default=False,
        metadata=_meta(
            "Use Tunnel URL in Slack",
            "When true, dashboard links posted to Slack (e.g. via /kirocrew dashboard) "
            "use the tunnel URL if one is active. When false (default), "
            "Slack links always use the configured dashboard origin or host:port. "
            "Disabled by default until the tunnel mechanism is scaled for general use.",
            tags=["slack"],
        ),
    )
    session_folder: str = field(
        default="",
        metadata=_meta(
            "Session Folder",
            "Optional sidebar folder for sessions that start on this channel. "
            "Empty (the default) files them in a 'Slack' folder, created on "
            "first use, while Show Slack Conversations In The Session List is "
            "on, and leaves them unfiled while it is off; any other value is the "
            "folder name, created when these settings are saved and marked with "
            "the channel's brand mark. A configured folder that no longer exists "
            "leaves conversations unfiled until the next save recreates it.",
            tags=["slack"],
        ),
    )
    show_in_session_list: bool = field(
        default=False,
        metadata=_meta(
            "Show Slack Conversations In The Session List",
            "List conversations that start in Slack (threads, DMs, channel "
            "mentions) in the dashboard's session list. Off (the default) "
            "keeps them out of the list only: they keep working in Slack, stay "
            "in History and search, and still raise approvals and "
            "notifications; nothing is closed or deleted. The conversation "
            "open in the dashboard, and one waiting on an approval or an "
            "answer, keep their rows. On, and with no Session Folder set, new "
            "ones are filed in a 'Slack' folder, created on first use. "
            "Sessions started in the dashboard and linked to Slack, and Slack "
            "code channel sessions with their helper agents, are always listed "
            "and stay in their own folders. No restart.",
            tags=["slack"],
        ),
    )
    auto_link_sessions: bool = field(
        default=False,
        metadata=_meta(
            "Connect New Sessions To Slack Automatically",
            "Open a Slack thread for every new dashboard session on its first "
            "message, exactly as the Connect to Slack button does, so you can "
            "follow and reply from Slack without clicking the button each time. "
            "The thread is created when the first message is sent, not when the "
            "tab opens, so an abandoned tab leaves nothing behind. Only sessions "
            "a person starts in the dashboard qualify: cron, app, sub-agent, "
            "incognito, temporary and channel-born sessions are never connected "
            "this way. The thread always opens in the owner's DM with the bot, "
            "which only the owner can read. Off by default. Takes effect on the "
            "next new session; no restart.",
            tags=["slack"],
        ),
    )
    agent_sessions: bool = field(
        default=False,
        metadata=_meta(
            "Agent Sessions",
            "Run Slack threads as Slack agent sessions: threads show a live status "
            "and title, and Slack's native Stop button cancels the turn. Adds the "
            "agent view (features.agent_view), the assistant:write scope and the "
            "agent-session events to the generated app manifest; an installed app "
            "needs that manifest update and a reinstall before it takes effect, and "
            "until then Slack behaves as before. Slack cannot switch an app back "
            "from agent_view to assistant_view. Off by default; no restart.",
            tags=["slack"],
        ),
    )
    code_channel_dispatch: bool = field(
        default=False,
        metadata=_meta(
            "Code Channel Dispatch",
            "Let a Slack code channel's own session hand work to worker sessions: "
            "create them, bind them to its work ledger and follow their status. "
            "Only on turns the owner started, only for workers it created itself, "
            "one level deep, filed in the channel's folder, with the channel's own "
            "approval mode and never more; channels shared with another "
            "organisation (Slack Connect) are excluded. "
            "Needs slack.code_channels on as well; a save that first "
            "turns that on from the settings page turns this on with it, unless a "
            "value is already stored (an explicit off is kept). Off keeps the full "
            "channel containment: a conductor in a code channel cannot hand off "
            "work. Off when unset, and a missing, unreadable or malformed value "
            "reads as off. Takes effect on the next call; no restart.",
            tags=["slack"],
        ),
    )
    thread_conductor: bool = field(
        default=False,
        metadata=_meta(
            "Conductor Threads",
            "Let the owner turn one Slack thread into a Conductor thread: the "
            "thread's own session may hand work to worker sessions, as a code "
            "channel's does, without the code-channel scopes. Only turns the owner "
            "drove, only workers it created itself, one level deep, filed beside it, "
            "never above its approval mode. By default only the owner's DM with the "
            "app and private channels; see thread_conductor_public_channels. Off by "
            "default. Turning it on also shows the thread's worker approval cards, "
            "its Stop button (`!stop`) and its restart resume in Slack. The cards and "
            "the resume are owner-only; the shared user who started the thread may "
            "also stop it. "
            "A missing, unreadable or malformed value reads as off. Takes effect on "
            "the next call; no restart.",
            tags=["slack"],
        ),
    )
    thread_conductor_public_channels: bool = field(
        default=False,
        metadata=_meta(
            "Conductor Threads In Public Channels",
            "Also admit Conductor threads in public channels. Every member of such a "
            "channel can read what the thread shows: the workers' titles, states, "
            "PRs and CI, and their approval cards. Off by default, which keeps "
            "Conductor threads to the owner's DM with the app and private channels "
            "(a channel made public later stops dispatching). Has no effect while "
            "slack.thread_conductor is off. A missing or malformed value reads as "
            "off; no restart.",
            tags=["slack"],
        ),
    )
    conductor_mode: bool | None = field(
        default=None,
        metadata=_meta(
            "Always use conductor mode",
            "Start every new Slack thread as a Conductor thread, as `!conductor` sent "
            "there does, and run every new code channel in conductor mode, on the "
            "conductor mode agent (agent.crew_mode_agent). A thread opens as one only "
            "where `!conductor` works for its sender: slack.thread_conductor must be "
            "on, and a public channel also needs "
            "slack.thread_conductor_public_channels. Anywhere else, and for a thread "
            "that already has a chat, the thread starts or stays a normal chat. For "
            "new code channels it overrides the code-channel default agent and the "
            "folder's agent, and a conductor hands work to helper agents, so "
            "slack.code_channel_dispatch should be on too. A thread or channel "
            "already running keeps what it has. Applies only where conductor mode is "
            "offered (every build but LTS). While unset, new threads start as normal "
            "chats and new code channels follow the earlier "
            "slack.code_channel_defaults.conductor_mode; a malformed value reads as "
            "unset. Takes effect on the next new thread or code channel; no restart.",
            tags=["slack"],
        ),
    )
    code_channels: bool = field(
        default=False,
        metadata=_meta(
            "Code Channels",
            "Let the agent open a Slack code channel for coding work: a channel "
            "that is one session, with a context bar and a diff tab. Adds "
            "features.code_channels and the code-channel scopes "
            "(code_channels:manage, chat:write.customize, canvases:write, "
            "channels:write.invites, groups:write.invites, pins:write) to the generated app "
            "manifest; an installed app needs that update and a reinstall, and the "
            "workspace must have Slack code channels enabled. Until both hold, "
            "Slack behaves as before. Off by default; no restart.",
            tags=["slack"],
        ),
    )
    slack_mcp: bool = field(
        default=False,
        metadata=_meta(
            "Slack Tools For Your Agents",
            "Let the same Slack app serve Slack's MCP server, so each person can "
            "connect their agents to Slack as themselves. Adds "
            "settings.is_mcp_enabled, oauth_config.pkce_enabled and the redirect URL "
            "http://localhost:48106/callback to the generated app manifest, and "
            "replaces its user scopes with the read-only ones Slack's MCP server "
            "needs (search, history, channel and user lists, files, canvases, "
            "lists); off, the manifest is unchanged. "
            "PKCE cannot be turned off again in Slack without Slack support, the "
            "app must stay internal (not publicly distributed), each person still "
            "connects on the Slack card under Settings > Connections & MCP with the "
            "app's Client ID and Client Secret, and Slack ends those "
            "sign-ins after 30 days. The settings page shows this switch only "
            "while Connections offers the Slack card, or while it is on. The "
            "gateway runs nothing for it. Off by default; no restart.",
            tags=["slack"],
        ),
    )
    code_channel_defaults: CodeChannelDefaultsConfig = field(
        default_factory=CodeChannelDefaultsConfig,
        metadata=_meta(
            "Code Channel Defaults",
            "Folder, agent, model, reasoning effort and approval mode a new "
            "code-channel session starts with. Takes effect on the next new code "
            "channel; no restart.",
            tags=["slack"],
        ),
    )
    shared_access: SlackSharedAccessConfig = field(
        default_factory=SlackSharedAccessConfig,
        metadata=_meta(
            "Shared Access",
            "Let other Slack users drive this Crew as you, at the trust level you set for them. Off by default.",
            tags=["slack"],
        ),
    )


ACTIVATION_ALWAYS = "always"  # Process every message
ACTIVATION_MENTION = "mention"  # Only respond when @mentioned
ACTIVATION_OBSERVE = "observe"  # Record messages, respond only when @mentioned (deep context)
ACTIVATION_REVIEW = "review"  # Generate response, show ephemeral draft for owner approval
ACTIVATION_OFF = "off"  # Ignore all messages completely — no history recorded
_VALID_ACTIVATIONS = frozenset(
    {ACTIVATION_ALWAYS, ACTIVATION_MENTION, ACTIVATION_OBSERVE, ACTIVATION_REVIEW, ACTIVATION_OFF}
)


@dataclass
class ChannelConfig:
    """Per-channel Slack configuration."""

    activation: str = field(
        default=ACTIVATION_MENTION,
        metadata=_meta(
            "Activation",
            "Channel activation mode.",
            enum=["always", "mention", "observe", "review", "off"],
        ),
    )
    agent: str = field(
        default="",
        metadata=_meta("Agent", "Agent override for this channel (empty = default)."),
    )
    bot: str = field(
        default="",
        metadata=_meta(
            "Channel Bot",
            "Crew Bot (a config.agents key) whose own chat answers every thread in this "
            "channel (empty = none). Set with !channel bot <name>.",
        ),
    )
    thread_follow: bool = field(
        default=True,
        metadata=_meta(
            "Thread Follow",
            "Respond to all messages in threads where bot was previously @mentioned.",
        ),
    )
    shared_agent: str = field(
        default="",
        metadata=_meta(
            "Agent Set By A Shared User",
            "Written by Crew, not by hand: the Crew Bot a shared user put this channel "
            "on with !channel agent. While it equals agent, a shared user may replace "
            "or clear that agent; otherwise only the owner may. Empty when the owner "
            "chose the agent. To make a shared user's agent yours, send !channel agent "
            "<name> or empty this key.",
        ),
    )
    show_thinking: bool | None = field(
        default=None,
        metadata=_meta(
            "Show Thinking",
            "Post the model's thinking as a thread reply in this channel. true or false "
            "wins over slack.show_thinking here; unset follows it.",
        ),
    )

    @classmethod
    def from_dict(cls, data: dict) -> ChannelConfig:
        section = SectionReader(cls, data)
        activation = section.get("activation")
        if activation not in _VALID_ACTIVATIONS:
            # Narrows to mention whatever the default is: a typo must not widen who
            # the channel answers.
            activation = ACTIVATION_MENTION
        agent = section.get("agent")
        shared_agent = section.get("shared_agent")
        return cls(
            activation=activation,
            agent=agent,
            bot=section.get("bot"),
            thread_follow=section.get("thread_follow"),
            # A mark that names another agent is stale (the agent was changed by
            # another writer since): the agent is the owner's, so the mark is dropped.
            shared_agent=shared_agent if shared_agent and shared_agent == agent else "",
            # Not a boolean reads as unset, so the channel follows slack.show_thinking.
            show_thinking=show if isinstance(show := section.get("show_thinking"), bool) else None,
        )


def drop_stale_shared_agents(data: dict) -> bool:
    """Remove each ``slack.channels.<id>.shared_agent`` that names another agent.

    The mark counts only beside the agent a shared user set. A raw edit that changes
    ``agent`` leaves the mark behind, and the owner naming that Bot again later would
    make it count again. Dropping it in the write that changes ``agent`` keeps the
    owner's agent the owner's. Changes *data* in place; returns whether a mark was removed.
    """
    slack = data.get("slack")
    channels = slack.get("channels") if isinstance(slack, dict) else None
    if not isinstance(channels, dict):
        return False
    changed = False
    for entry in channels.values():
        if (
            isinstance(entry, dict)
            and "shared_agent" in entry
            and entry["shared_agent"] != entry.get("agent")
        ):
            del entry["shared_agent"]
            changed = True
    return changed


_VALID_CHANNEL_PREFIXES = ("C", "D", "G")


def _validate_activation(value: str) -> str:
    """Return *value* if it is a valid activation mode, else ``mention`` (deny-by-default)."""
    return value if value in _VALID_ACTIVATIONS else ACTIVATION_MENTION


def _validate_tracking_channels(raw: list) -> list[dict]:
    """Validate and coerce tracking_channels entries.

    Accepted formats:
    - ``{"channel_id": "C...", "name": "..."}`` — passed through
    - ``"C..."`` (bare string) — auto-coerced to ``{"channel_id": "C..."}`` with a warning

    Rejects entries that are neither strings starting with C/D/G nor dicts with channel_id.
    """
    # Once per disk read of the config files, since ``load()`` runs this on every call.
    # Imported here, so this owner's module-scope imports stay downward.
    from kiro_crew.config.sections_agent_fields import _warn_agent_field_once

    if not raw:
        return []
    result: list[dict] = []
    coerced = 0
    rejected = 0
    for entry in raw:
        if isinstance(entry, dict) and entry.get("channel_id"):
            result.append(entry)
        elif isinstance(entry, str) and len(entry) > 1 and entry[0] in _VALID_CHANNEL_PREFIXES:
            result.append({"channel_id": entry})
            coerced += 1
        else:
            rejected += 1
    if coerced:
        _warn_agent_field_once(
            "Config: slack.tracking_channels has %d bare string(s) — auto-coerced to "
            '{"channel_id": "..."} format. Prefer: [{"channel_id": "C...", "name": "..."}]',
            coerced,
        )
    if rejected:
        _warn_agent_field_once(
            "Config: slack.tracking_channels has %d invalid entries (expected objects with "
            '"channel_id" field or bare channel ID strings starting with C/D/G). '
            "These entries were ignored.",
            rejected,
        )
    return result


def _validate_allowed_users(raw: list) -> list[dict]:
    """Validate and coerce ``slack.allowed_users`` entries to the canonical shape.

    The canonical entry is ``{"slack_id": "U...", "name": "..."}`` — the key the
    allowlist writer persists and every reader looks up.
    ``slack/gateway_runtime/orchestrator_init.py`` builds a ``set`` of these ids, so a non-string ``slack_id`` (a list or dict from a
    hand-edited config) would raise ``TypeError: unhashable type`` at gateway
    startup; the id must therefore be a non-empty string to be kept.

    A ``user_id`` key with no usable ``slack_id`` is the common near-miss spelling.
    Its value moves under ``slack_id`` rather than being dropped: a dropped entry
    makes ``config get slack.allowed_users`` read back ``[]`` while the write
    succeeded, which reads as a failed save. Coercion emits one warning.

    Accepted:
    - ``{"slack_id": "U...", ...}`` with a non-empty string ``slack_id`` — passed
      through (``name`` and any extra keys kept)
    - ``{"user_id": "U...", ...}`` whose ``slack_id`` is absent or unusable and whose
      ``user_id`` is a non-empty string — the ``user_id`` value becomes ``slack_id``,
      with a warning; other keys except ``slack_id``/``user_id`` are kept

    Any other entry is ignored.
    """
    # Once per disk read of the config files, since ``load()`` runs this on every call.
    # Imported here, so this owner's module-scope imports stay downward.
    from kiro_crew.config.sections_agent_fields import _warn_agent_field_once

    if not raw:
        return []

    def _usable_id(value: object) -> str | None:
        return value if isinstance(value, str) and value else None

    result: list[dict] = []
    coerced = 0
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        if _usable_id(entry.get("slack_id")) is not None:
            result.append(entry)
            continue
        user_id = _usable_id(entry.get("user_id"))
        if user_id is not None:
            # Move the near-miss ``user_id`` value under ``slack_id``. Build a new
            # dict so the original is untouched and the key order reads ``slack_id``
            # first; drop the source ``user_id`` and any unusable ``slack_id`` so
            # neither clobbers the resolved id.
            renamed = {"slack_id": user_id}
            renamed.update({k: v for k, v in entry.items() if k not in ("user_id", "slack_id")})
            result.append(renamed)
            coerced += 1
    if coerced:
        _warn_agent_field_once(
            'Config: slack.allowed_users has %d entry(ies) with a "user_id" key — '
            'auto-coerced to {"slack_id": "..."} format. '
            'Prefer: [{"slack_id": "U...", "name": "..."}]',
            coerced,
        )
    return result
