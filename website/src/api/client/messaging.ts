/**
 * Messaging-channel integrations: config read/save for Slack, Discord,
 * Telegram, WeCom, Feishu, Webex, iMessage, Teams, Weixin and WhatsApp, the
 * Weixin and WhatsApp QR pairing, unlink and groups, and the effective
 * per-channel governance decision.
 */

import type { ClientTransport } from './transport'

/** A registered Slack Code switch: its `slack.<key>` config key, the
 *  manifest feature it renders and the key the GET reports it under. The union
 *  mirrors the server's `slack_manifest.FEATURES`; a new switch is
 *  registered by adding its key here (and to `SLACK_CODE_SWITCHES`), and the
 *  config, save and capability fields below follow from it. */
export type SlackCodeSwitchKey = 'agent_sessions' | 'code_channels' | 'slack_mcp'

/** Per registered switch, the toggle as saved (`<key>`) and whether the
 *  installed app can run it (`<key>_capability`; absent for a manifest-only
 *  switch such as `slack_mcp`, which the gateway runs nothing for). */
export type SlackCodeSwitchFields =
  & { [K in SlackCodeSwitchKey]?: boolean }
  & { [K in SlackCodeSwitchKey as `${K}_capability`]?: SlackCapability }

/** Slack config as returned by GET /api/slack/config (secrets masked). */
export interface SlackConfigData extends SlackCodeSwitchFields {
  /** Connections offers the Slack card, the only way to use what the Slack MCP
   *  switch adds; without it the page hides that switch unless it is on. */
  slack_mcp_card?: boolean
  connected: boolean
  connect_error: string
  configured: boolean
  read_only: boolean
  bot_token_set: boolean
  app_token_set: boolean
  bot_token_preview: string
  app_token_preview: string
  owner_id: string
  command: string
  allowed_enterprise_ids: string[]
  /** `slack.tracking_channels`, IDs only: the channels the agent may post to.
   *  Absent on an older gateway. */
  tracking_channels?: string[]
  reactions_enabled: boolean
  show_thinking: boolean
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
  /** Open a Slack thread in the owner's bot DM for every new dashboard session on its first message. */
  auto_link_sessions?: boolean
  /** `slack.show_in_session_list`: list conversations that start in Slack in the session list (off by default). */
  show_in_session_list?: boolean
  /** `slack.code_channel_dispatch`: let a code channel's conductor hand work to
   *  worker sessions. The sub-toggle under Code channels; off when unset. */
  code_channel_dispatch?: boolean
  /** Turning Code channels on now also turns helper agents on: neither config
   *  file stores a value yet (an explicit off is kept). Absent reads as false. */
  code_channel_dispatch_on_enable?: boolean
  /** `config.local.json` sets `slack.code_channel_dispatch`, so a save here cannot
   *  change it (the server refuses one with 409). */
  code_channel_dispatch_overlay?: boolean
  /** `pinned`: the value shown is the one `config.local.json` sets; `unreadable`:
   *  the file cannot be read, so what it sets is unknown; `absent`: not set there. */
  code_channel_dispatch_overlay_state?: 'pinned' | 'unreadable' | 'absent'
  /** Where `config.local.json` is, home shown as `~` (for the notes that name it). */
  code_channel_dispatch_overlay_path?: string
  /** What a new code-channel session starts with (null = not set here). */
  code_channel_defaults?: SlackCodeChannelDefaults
  /** How a new code-channel session resolves right now, from the saved defaults. */
  code_channel_effective?: SlackCodeChannelEffective
  /** Saved defaults that no longer resolve: "folder_missing", "agent_missing". */
  code_channel_warnings?: string[]
  /** What an unset default folder means: the auto folder (top level), its id
   *  once it exists, and the agent an earlier release created it with. */
  code_channel_auto_folder?: SlackCodeAutoFolder
  /** `slack.conductor_mode`, "Always use conductor mode", as chosen: new threads
   *  open as Conductor threads and new code channels run in conductor mode. null
   *  (or absent) is never chosen: threads start as normal chats, and new code
   *  channels follow `code_channel_defaults.conductor_mode`. */
  conductor_mode?: boolean | null
  /** The conductor mode agent (`agent.crew_mode_agent`) "Always use conductor mode" runs. */
  code_channel_conductor_agent?: string
  /** Whether `config.local.json` sets `slack.conductor_mode`:
   *  `pinned` or `unreadable` disables the switch (the PUT refuses a change). */
  conductor_mode_overlay_state?: 'pinned' | 'unreadable' | 'absent'
  /** The agents the code-channel default-agent picker offers; null when they
   *  could not be listed. */
  code_channel_agents?: string[] | null
}

export interface SlackCodeAutoFolder {
  name: string
  /** The `default_agent` earlier releases created the folder with: still on the
   *  auto folder, it reads as no folder agent (the folder was never edited). */
  legacy_agent: string
  id: string | null
  /** Two top-level folders share the name: neither is used and none is created. */
  ambiguous?: boolean
}

/** One feature's capability. reason: "" | missing_scope | feature_disabled |
 *  not_allowed_token_type | scopes_unknown. */
export interface SlackCapability {
  available: boolean
  reason: string
  /** The bot scope the feature needs (e.g. code_channels:manage). */
  scope: string
}

/** `slack.code_channel_defaults`. Every field optional; null falls through. */
export interface SlackCodeChannelDefaults {
  folder: string | null
  agent: string | null
  model: string | null
  reasoning_effort: string | null
  /** "trust_reads" | "trust"; null is "ask" (Normal). */
  approval_mode?: string | null
  /** Read-only: "Always use conductor mode" as a new code channel reads it, which
   *  is the earlier code-channel key while `slack.conductor_mode` is unset. */
  conductor_mode?: boolean | null
}

/** The effective start state of a new code-channel session. */
export interface SlackCodeChannelEffective {
  folder: { id: string; path: string; project_dir: string; default_agent: string } | null
  agent: string | null
  /** "conductor" | "default" | "folder" | "slack" | "" */
  agent_source: string
  model: string | null
  reasoning_effort: string | null
  project_dir: string | null
  /** "folder" | "origin" | "" */
  project_source: string
  /** "ask" | "trust_reads" | "trust": the approval mode the session is created in. */
  approval_mode?: string
  /** The agent Slack uses when nothing else names one. */
  slack_agent: string
  /** The folder's path; the auto folder's name when no folder is set. */
  folder_path?: string | null
  /** The auto folder does not exist yet; the first code channel creates it. */
  folder_auto_create?: boolean
}

/** One manifest delta: what a switch adds to (or removes from) the Slack app. */
export interface SlackManifestChange {
  added_scopes: string[]
  removed_scopes: string[]
  added_events: string[]
  removed_events: string[]
  added_features: string[]
  removed_features: string[]
  /** `oauth_config.scopes.user`: a bot token cannot confirm these. */
  added_user_scopes: string[]
  /** User scopes the switch drops from the manifest (Slack tools drops `search:read`). */
  removed_user_scopes: string[]
  /** `<path>: <value>` lines (`settings.is_mcp_enabled: true`); unconfirmable too. */
  added_settings: string[]
}

/** GET /api/slack/manifest/status: the installed app vs the manifest the switches need. */
export interface SlackManifestStatus {
  features: string[]
  required_scopes: string[]
  required_events: string[]
  required_features: string[]
  /** Per switch, what turning it on adds to the base manifest. */
  feature_changes: Record<string, SlackManifestChange>
  install: {
    /** up_to_date | needs_update | feature_disabled | unknown | not_configured | token_rejected */
    status: string
    missing_scopes: string[]
    extra_scopes: string[]
    disabled_features: string[]
    app_id: string
    team_id: string
    reason: string
  }
  /** The app's App Manifest page on api.slack.com, when Slack named the app. */
  app_manifest_url: string | null
  /** The app's Basic Information page (App-Level Tokens); absent on an older gateway. */
  app_basic_info_url?: string | null
  /** A link that opens the bot's DM in Slack; absent on an older gateway. */
  app_dm_url?: string | null
}

/** One person on `slack.shared_access.user_ids`, and whether they are admitted. */
export interface SlackSharedUser {
  user_id: string
  /** Slack display or real name; "" when Slack gave none or was not asked. */
  name: string
  /** Admitted: on the list ("listed"), or confirmed by Slack ("ok") when
   *  `verify_with_slack` is on. */
  confirmed: boolean
  /** "listed" | "ok" | "user_not_found" | "bot_user" | "deactivated" |
   *  "other_workspace" | "owner" | "unverifiable" | "malformed_id" */
  reason: string
  /** The role the owner stored; absent for the owner's own ID and on an older gateway. */
  role?: SlackSharedRole
  /** The name the owner stored for this person; "" when none. */
  stored_name?: string
  /** The person's own permission lines; empty when the list does not load whole. */
  lines?: string[]
  /** False when the person's list is over a size limit or holds a line that cannot be used. */
  lines_ok?: boolean
}

/** A listed person's role. The owner has none. */
export type SlackSharedRole = 'member' | 'guest'

/** GET /api/slack/shared-access. */
export interface SlackSharedAccessData {
  enabled: boolean
  /** Slack checks each listed id (`slack.shared_access.verify_with_slack`); absent on an older gateway. */
  verify_with_slack?: boolean
  users: SlackSharedUser[]
  /** True on a remote session: writes are accepted from this machine only. */
  read_only: boolean
  /** The lines for every listed person; `ok` is false when the list does not load whole. Absent on an older gateway. */
  everyone?: { lines: string[]; ok: boolean }
  /** Size limits of a name and of each list of lines. Absent on an older gateway. */
  limits?: { name: number; person_lines: number; person_chars: number; everyone_lines: number; everyone_chars: number }
}

/** Writable Slack config fields sent to PUT /api/slack/config. Each registered
 *  Slack Code switch is sent under its own `slack.<key>` key. */
export interface SlackConfigSave extends Partial<Record<SlackCodeSwitchKey, boolean>> {
  bot_token: string
  bot_token_clear: boolean
  app_token: string
  app_token_clear: boolean
  owner_id: string
  command: string
  allowed_enterprise_ids: string[]
  /** Tracked channels to add and to remove, as an edit: a channel added in
   *  Slack since the page loaded, and each entry's activation and agent, stay. */
  tracking_channels_add?: string[]
  tracking_channels_remove?: string[]
  reactions_enabled: boolean
  show_thinking: boolean
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
  /** Open a Slack thread in the owner's bot DM for every new dashboard session on its first message. */
  auto_link_sessions?: boolean
  /** `slack.show_in_session_list`: list conversations that start in Slack in the session list (off by default). */
  show_in_session_list?: boolean
  /** Sent when its switch is flipped, and with the flip that turns Code channels on. */
  code_channel_dispatch?: boolean
  /** `slack.conductor_mode`, "Always use conductor mode". Sent when the switch is
   *  flipped; an off is stored as false. */
  conductor_mode?: boolean
  /** Keys sent replace the stored value (null clears); omitted keys are kept. */
  code_channel_defaults?: Partial<Omit<SlackCodeChannelDefaults, 'conductor_mode'>>
}

/** Discord config as returned by GET /api/discord/config (secret masked). */
export interface DiscordConfigData {
  connected: boolean
  connect_error: string
  configured: boolean
  read_only: boolean
  bot_token_set: boolean
  bot_token_preview: string
  enabled: boolean
  allowed_user_ids: string[]
  allowed_thread_ids: string[]
  /** Shared server channels an approved user may start a turn in. */
  allowed_channel_ids: string[]
  /** Promote an allowed-channel message into a fresh public thread. Default on. */
  auto_thread: boolean
  soft_threshold_pct: number
  /** Phase-reaction ladder on the user's own message. Default on. */
  reactions_enabled: boolean
  /** Surface the model's reasoning as a Discord subtext note. Default off. */
  show_thinking: boolean
  /** The "Finished in … · ctx …%" line under each reply. Default on. */
  show_timing_footer?: boolean
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
  /**
   * The connected bot's invite links (OAuth authorize URLs): server threads, and
   * DMs only. Empty while the bot is not connected, since the application id comes
   * from the live connection.
   */
  install_url?: string
  install_url_dm_only?: string
}

/** GET /api/discord/intents: what Discord says the bot's Message Content intent is set to. */
export interface DiscordIntentsData {
  /** "limited" is on, capped at 100 servers until the app is verified. */
  message_content: 'enabled' | 'limited' | 'disabled' | 'unknown'
  /** The app's id (a snowflake), or "" when the check got no answer. */
  application_id: string
  /** Why the check got no answer: a status code or an error type. */
  error: string
}

/** Telegram config as returned by GET /api/telegram/config (secret masked). */
export interface TelegramConfigData {
  connected: boolean
  connect_error: string
  configured: boolean
  read_only: boolean
  bot_token_set: boolean
  bot_token_preview: string
  enabled: boolean
  allowed_user_ids: string[]
  soft_threshold_pct: number
  /** Post the model's reasoning after each answer as a collapsed quote. */
  show_thinking?: boolean
  /** Speak each answer as a voice/audio message alongside the text. */
  voice_replies?: boolean
  // Forum per-topic config. chat_ids are negative supergroup ids as strings.
  allow_forum?: boolean
  allowed_forum_chat_ids?: string[]
  /** When to answer inside an allow-listed topic: "always" | "mention" | "off". */
  forum_activation?: string
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
}

/** Writable Discord config fields sent to PUT /api/discord/config. */
export interface DiscordConfigSave {
  bot_token: string
  bot_token_clear: boolean
  enabled: boolean
  allowed_user_ids: string[]
  allowed_thread_ids: string[]
  allowed_channel_ids: string[]
  auto_thread: boolean
  soft_threshold_pct: number
  reactions_enabled: boolean
  show_thinking: boolean
  show_timing_footer?: boolean
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
}

/** Writable Telegram config fields sent to PUT /api/telegram/config. */
export interface TelegramConfigSave {
  bot_token: string
  bot_token_clear: boolean
  enabled: boolean
  allowed_user_ids: string[]
  soft_threshold_pct: number
  show_thinking?: boolean
  voice_replies?: boolean
  allow_forum?: boolean
  allowed_forum_chat_ids?: string[]
  forum_activation?: string
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
}

/** WeCom config as returned by GET /api/wecom/config (secrets masked). */
export interface WeComConfigData {
  connected: boolean
  connect_error: string
  configured: boolean
  read_only: boolean
  /** Primary secret slot = WECOM_SECRET. */
  bot_token_set: boolean
  bot_token_preview: string
  /** Second credential slot = WECOM_BOT_ID. */
  bot_id_set: boolean
  bot_id_preview: string
  enabled: boolean
  allowed_user_ids: string[]
  /** Explicit opt-in: every org member may DM the bot (allow-list bypassed). */
  allow_all_users: boolean
  soft_threshold_pct: number
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
}

/** Writable WeCom config fields sent to PUT /api/wecom/config. */
export interface WeComConfigSave {
  bot_token: string
  bot_token_clear: boolean
  bot_id: string
  bot_id_clear: boolean
  enabled: boolean
  allowed_user_ids: string[]
  allow_all_users: boolean
  soft_threshold_pct: number
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
}

/** Feishu (飞书/Lark) config as returned by GET /api/feishu/config (secrets masked). */
export interface FeishuConfigData {
  /** Receiver-thread liveness, not a credential probe — see DashboardState. */
  connected: boolean
  connect_error: string
  configured: boolean
  read_only: boolean
  /** Primary secret slot = FEISHU_APP_SECRET. */
  bot_token_set: boolean
  bot_token_preview: string
  /** Second credential slot = FEISHU_APP_ID. */
  bot_id_set: boolean
  bot_id_preview: string
  enabled: boolean
  /** Stored as feishu.allowed_open_ids; the shared panel's user allow-list. */
  allowed_user_ids: string[]
  /** Whether group conversations are served at all (fails closed). */
  allow_group: boolean
  allowed_group_ids: string[]
  soft_threshold_pct: number
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
  /**
   * Whether lark-oapi (the optional [feishu] extra) is importable by the gateway
   * process. False means the channel is skipped at boot however complete the
   * rest of this config is.
   */
  sdk_installed?: boolean
  /** False where a pip install cannot work: bundled app, no pip, PEP 668. */
  sdk_install_supported?: boolean
  /** Install command naming the gateway's OWN interpreter; "" when not useful. */
  sdk_install_command?: string
  /** True on the desktop app while the SDK is missing: the panel installs it itself. */
  sdk_install_in_app?: boolean
}

/** Writable Feishu config fields sent to PUT /api/feishu/config. */
export interface FeishuConfigSave {
  bot_token: string
  bot_token_clear: boolean
  bot_id: string
  bot_id_clear: boolean
  enabled: boolean
  allowed_user_ids: string[]
  allow_group: boolean
  allowed_group_ids: string[]
  soft_threshold_pct: number
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
}

/** Webex config as returned by GET /api/webex/config (secret masked). */
export interface WebexConfigData {
  connected: boolean
  connect_error: string
  configured: boolean
  read_only: boolean
  bot_token_set: boolean
  bot_token_preview: string
  enabled: boolean
  allowed_emails: string[]
  /** Answer in group spaces as well as DMs. Off by default: a reply in a space is
   *  visible to every member, including people not on the email allow-list. */
  allow_group_rooms: boolean
  /** Spaces the bot may answer in. Empty = deny all, so the switch alone grants nothing. */
  allowed_room_ids: string[]
  /** Reply under the message's own thread when it has one. */
  reply_in_thread: boolean
  /** Context % at which the bot suggests /compact instead of auto-compacting. */
  soft_threshold_pct: number
  /** Context % at which it force-compacts so the window never overflows. */
  hard_threshold_pct: number
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
}

/** Writable Webex config fields sent to PUT /api/webex/config. */
export interface WebexConfigSave {
  bot_token: string
  bot_token_clear: boolean
  enabled: boolean
  allowed_emails: string[]
  allow_group_rooms: boolean
  allowed_room_ids: string[]
  reply_in_thread: boolean
  soft_threshold_pct: number
  hard_threshold_pct: number
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
}

/**
 * iMessage channel status + config, from GET /api/imessage/config.
 *
 * The only channel payload with no credential in it: the transport is the
 * operator's own Messages.app, so there is nothing to mask or rotate.
 */
export interface IMessageConfigData {
  connected: boolean
  connect_error: string
  configured: boolean
  read_only: boolean
  /** False off macOS, where there is no iMessage to reach. */
  supported: boolean
  enabled: boolean
  db_path: string
  allowed_handles: string[]
  service: string
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
}

/** Writable iMessage config fields sent to PUT /api/imessage/config. */
export interface IMessageConfigSave {
  enabled: boolean
  db_path: string
  allowed_handles: string[]
  service: string
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
}

/**
 * Signal channel status + config, from GET /api/signal/config.
 *
 * No credential: signal-cli keeps the account's keys in its own store. No
 * binary path either — which signal-cli runs is fixed in code (plus the
 * KIROCREW_SIGNAL_CLI environment variable), so the payload only says whether
 * one was found.
 */
export interface SignalConfigData {
  connected: boolean
  connect_error: string
  configured: boolean
  read_only: boolean
  /** Whether a usable signal-cli executable resolved on the gateway host. */
  cli_found: boolean
  enabled: boolean
  /** The +E.164 number signal-cli runs as ("" = not set). */
  account: string
  /** +E.164 numbers or ACI UUIDs allowed to message the agent; empty = deny all. */
  allowed_numbers: string[]
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
  /** Who may approve tools and use /stop, by the transport's own rule for the
   *  saved roster: the account itself, the sole allowed entry, or nobody. */
  operator_mode?: SignalOperatorMode
}

/** `signal_cli.transport.operator_mode`'s answers. */
export type SignalOperatorMode = 'account' | 'sole_entry' | 'none'

/** Writable Signal config fields sent to PUT /api/signal/config. Any other key
 *  is refused by the server. */
export interface SignalConfigSave {
  enabled: boolean
  account: string
  allowed_numbers: string[]
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
}

/** Microsoft Teams channel status + config, from GET /api/teams/config. */export interface TeamsConfigData {
  connected: boolean
  connect_error: string
  configured: boolean
  read_only: boolean
  app_id_set: boolean
  app_password_set: boolean
  enabled: boolean
  /** Azure AD tenant id for a single-tenant bot; "" = multi-tenant. Not a secret. */
  tenant_id: string
  allowed_emails: string[]
  /**
   * Whether PyJWT is importable in the gateway's environment. The inbound Bot
   * Framework webhook validates a signed JWT, so the channel refuses to start
   * without it and the panel has to say so — optional because a gateway that
   * predates the field sends none, and absent must not read as false.
   */
  jwt_available?: boolean
  /** Whether the channel's optional SDK (PyJWT, the [teams] extra) is importable by the gateway;
   *  absent from a gateway that predates the field, which must not read as false. */
  sdk_installed?: boolean
  /** False where a pip install cannot work: bundled app, no pip, PEP 668. */
  sdk_install_supported?: boolean
  /** Install command naming the gateway's OWN interpreter; "" when not useful. */
  sdk_install_command?: string
  /** Context percentage at which the channel nudges the user to compact. */
  soft_threshold_pct?: number
  /** Context percentage at which the channel compacts without being asked. */
  hard_threshold_pct?: number
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
}

/** Weixin (iLink personal WeChat) config from GET /api/weixin/config.
 *  There is no credential field: the bot credential is obtained through the QR
 *  login flow and stored server-side, so the client only sees status. */
export interface WeixinConfigData {
  connected: boolean
  connect_error: string
  configured: boolean
  read_only: boolean
  credential_set: boolean
  enabled: boolean
  account_id: string
  dm_policy: string
  allowed_user_ids: string[]
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
}

/** Writable Teams config fields sent to PUT /api/teams/config. The secret
 *  (app_password) is write-only and stored in .env, never config.json. */
export interface TeamsConfigSave {
  app_id: string
  app_password: string
  app_password_clear: boolean
  tenant_id: string
  enabled: boolean
  allowed_emails: string[]
  /**
   * Context thresholds, as whole percentages in 1..100 with
   * `hard_threshold_pct >= soft_threshold_pct`. The backend answers 400 with a
   * machine-readable `code` when the pair violates that, so the panel checks it
   * client-side first.
   */
  soft_threshold_pct: number
  hard_threshold_pct: number
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
}

/** Writable Weixin config fields sent to PUT /api/weixin/config. */
export interface WeixinConfigSave {
  enabled: boolean
  dm_policy: string
  allowed_user_ids: string[]
  disconnect: boolean
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
}

/** One opted-in WhatsApp group, as stored in config and edited in the panel. */
export interface WhatsAppGroup {
  /** The group JID (e.g. 1203...@g.us). */
  jid: string
  /** Human label shown in the editor (from get_joined_groups or typed in). */
  name: string
  /** How the agent participates: only when @-mentioned, when its rules say it
   *  can help, or off (opted out while kept in the list). */
  mode: 'mention' | 'rules' | 'off'
  /** Free-text rules injected when mode='rules' — when the agent may speak. */
  rules: string
  /** Minimum seconds between agent replies in this group (anti-flood). */
  cooldown_s: number
  /** Numbers admitted in this group in place of the global allowed_wa_ids.
   *  Absent means the global list applies; carried through edits unchanged. */
  allowed_wa_ids?: string[]
}

/** WhatsApp (personal account, QR-paired via neonize) config from
 *  GET /api/whatsapp/config. There is no credential field: pairing is done by
 *  QR scan and the session lives server-side in the neonize SQLite store, so
 *  the client only ever sees connection status + policy. */
export interface WhatsAppConfigData {
  configured: boolean
  connected: boolean
  connect_error: string
  /** Whether `connect_error` reports a failure (a broken link, a missing SDK, a
   *  start exception) rather than a step still to take, such as the pairing
   *  instruction. Absent from a gateway that predates the field. */
  connect_failed?: boolean
  read_only: boolean
  enabled: boolean
  /** Who may DM the agent: only the linked number (self), an allow-list, anyone
   *  (open), or nobody (disabled). */
  dm_policy: 'self' | 'allowlist' | 'open' | 'disabled'
  /** Allowed WhatsApp numbers (digits only, no @-suffix) when dm_policy is
   *  'allowlist'. Empty = deny all (fail closed). */
  allowed_wa_ids: string[]
  groups: WhatsAppGroup[]
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
  /** Pairing/connection lifecycle: unpaired → pairing → connected, or a terminal
   *  logged_out / banned / error. Drives the status badge. */
  state: 'unpaired' | 'pairing' | 'connected' | 'logged_out' | 'banned' | 'error'
  /** Whether the channel's optional SDK (neonize, the [whatsapp] extra) is importable by the gateway;
   *  absent from a gateway that predates the field, which must not read as false. */
  sdk_installed?: boolean
  /** False where a pip install cannot work: bundled app, no pip, PEP 668. */
  sdk_install_supported?: boolean
  /** Install command naming the gateway's OWN interpreter; "" when not useful. */
  sdk_install_command?: string
}

/** Writable WhatsApp config fields sent to PUT /api/whatsapp/config. */
export interface WhatsAppConfigSave {
  enabled: boolean
  dm_policy: 'self' | 'allowlist' | 'open' | 'disabled'
  allowed_wa_ids: string[]
  groups: WhatsAppGroup[]
  /** Sidebar folder this channel's sessions are filed into ("" = off, the default). */
  session_folder?: string
}

export function createMessagingEndpoints({ get, post, put, del, j }: ClientTransport) {
  const channelConfigs = {
    // Slack integration config
    getSlackConfig: () => get('/api/slack/config').then(j) as Promise<SlackConfigData>,
    /** With *alias*, the manifest and create link for a NEW app named after it;
     *  without, the ones for this install (alias read back from `slack.command`). */
    getSlackManifest: (alias?: string) => get(`/api/slack/manifest${alias ? `?alias=${encodeURIComponent(alias)}` : ''}`).then(j) as Promise<{ alias: string; manifest: string; create_url: string; command?: string; features?: string[]; org_guide_url?: string | null }>,
    getSlackManifestStatus: (refresh = false) => get(`/api/slack/manifest/status${refresh ? '?refresh=1' : ''}`).then(j) as Promise<SlackManifestStatus>,
    /** The agents a defaults save accepts with default folder *folder* ('' = the auto folder). */
    getSlackCodeChannelAgents: (folder: string) => get(`/api/slack/code-channel-agents?folder=${encodeURIComponent(folder)}`).then(j) as Promise<{ agents: string[] | null }>,
    saveSlackConfig: (body: Partial<SlackConfigSave>) => put('/api/slack/config', body).then(j) as Promise<{ ok: boolean; restart_required: boolean; reconnect_required?: boolean; verify_warning: string }>,
    /** Re-run the Slack handshake from the saved credentials, without a gateway restart. */
    reconnectSlack: () => post('/api/slack/reconnect', {}).then(j) as Promise<{ connected: boolean; connect_error: string }>,
    getSlackSharedAccess: () => get('/api/slack/shared-access').then(j) as Promise<SlackSharedAccessData>,
    setSlackSharedAccess: (enabled: boolean) => put('/api/slack/shared-access', { enabled, confirm: enabled }).then(j) as Promise<{ ok: boolean; enabled: boolean }>,
    /** Add one person by Slack member ID or by email (the server looks the email up and keeps the ID). */
    addSlackSharedUser: (target: { user_id: string } | { email: string }) => post('/api/slack/shared-access/users', target).then(j) as Promise<{ ok: boolean; user: SlackSharedUser }>,
    removeSlackSharedUser: (userId: string) => del('/api/slack/shared-access/users/' + encodeURIComponent(userId)).then(j) as Promise<{ ok: boolean }>,
    /** Set one listed person's role or name. `member` carries the confirm the server asks for: call it only after the page's confirm dialog. */
    setSlackSharedPerson: (userId: string, change: { role: SlackSharedRole } | { name: string }) =>
      put('/api/slack/shared-access/users/' + encodeURIComponent(userId), 'role' in change && change.role === 'member' ? { ...change, confirm: true } : change)
        .then(j) as Promise<{ ok: boolean; user_id: string; role: SlackSharedRole; stored_name: string }>,
    // Discord integration config
    getDiscordConfig: () => get('/api/discord/config').then(j) as Promise<DiscordConfigData>,
    getDiscordIntents: () => get('/api/discord/intents').then(j) as Promise<DiscordIntentsData>,
    saveDiscordConfig: (body: Partial<DiscordConfigSave>) => put('/api/discord/config', body).then(j) as Promise<{ ok: boolean; restart_required: boolean; verify_warning: string; reconnect_error?: string }>,
    // Telegram integration config
    getTelegramConfig: () => get('/api/telegram/config').then(j) as Promise<TelegramConfigData>,
    saveTelegramConfig: (body: Partial<TelegramConfigSave>) => put('/api/telegram/config', body).then(j) as Promise<{ ok: boolean; restart_required: boolean; verify_warning: string }>,
    getWeComConfig: () => get('/api/wecom/config').then(j) as Promise<WeComConfigData>,
    getFeishuConfig: () => get('/api/feishu/config').then(j) as Promise<FeishuConfigData>,
    saveFeishuConfig: (body: Partial<FeishuConfigSave>) => put('/api/feishu/config', body).then(j) as Promise<{ ok: boolean; restart_required: boolean; verify_warning: string }>,
    installFeishuSdk: () => post('/api/feishu/sdk/install', {}).then(j) as Promise<{ ok: boolean; restart_required: boolean }>,
    saveWeComConfig: (body: Partial<WeComConfigSave>) => put('/api/wecom/config', body).then(j) as Promise<{ ok: boolean; restart_required: boolean; verify_warning: string }>,
    // Webex integration config
    getWebexConfig: () => get('/api/webex/config').then(j) as Promise<WebexConfigData>,
    saveWebexConfig: (body: Partial<WebexConfigSave>) => put('/api/webex/config', body).then(j) as Promise<{ ok: boolean; restart_required: boolean; verify_warning: string }>,
    // iMessage — no credential to send or mask; the transport is the operator's
    // own Messages.app on this machine.
    getIMessageConfig: () => get('/api/imessage/config').then(j) as Promise<IMessageConfigData>,
    saveIMessageConfig: (body: Partial<IMessageConfigSave>) => put('/api/imessage/config', body).then(j) as Promise<{ ok: boolean; restart_required: boolean; verify_warning: string }>,
    // Signal — a local signal-cli, no credential and no settable binary path.
    getSignalConfig: () => get('/api/signal/config').then(j) as Promise<SignalConfigData>,
    saveSignalConfig: (body: Partial<SignalConfigSave>) => put('/api/signal/config', body).then(j) as Promise<{ ok: boolean; restart_required: boolean; verify_warning: string }>,
    // Effective per-channel governance policy decision: { slack: true, discord: false, ... }
    // (true = permitted, false = denied by the `channels` policy, null = governance
    // evaluation transiently failed → shown as "unavailable", NOT "Off by admin").
    // All-true when no policy governs channels (standard build). Drives the Settings
    // channel-tab "Off by admin" greying — the editable panel is replaced by a
    // disabled/unavailable state.
    getGovernanceChannels: () => get('/api/governance/channels').then(j) as Promise<Record<string, boolean | null>>,
    getTeamsConfig: () => get('/api/teams/config').then(j) as Promise<TeamsConfigData>,
    saveTeamsConfig: (body: Partial<TeamsConfigSave>) => put('/api/teams/config', body).then(j) as Promise<{ ok: boolean; restart_required: boolean; verify_warning: string }>,
    // Weixin (iLink personal WeChat) — QR login flow. The bot credential is
    // written server-side; the client only ever sees connection status.
    getWeixinConfig: () => get('/api/weixin/config').then(j) as Promise<WeixinConfigData>,
    saveWeixinConfig: (body: Partial<WeixinConfigSave>) => put('/api/weixin/config', body).then(j) as Promise<{ ok: boolean; restart_required: boolean }>,
    weixinQrStart: () => post('/api/channels/weixin/qr/start', {}).then(j) as Promise<{ session_id: string; qrcode_img_content: string; error?: string }>,
    weixinQrStatus: (sessionId: string) => get(`/api/channels/weixin/qr/status?session_id=${encodeURIComponent(sessionId)}`).then(j) as Promise<{ status: string; connected?: boolean; account_id?: string; error?: string }>,

    // WhatsApp (personal account, QR-paired via neonize) — QR pairing flow. The
    // session lives server-side in the neonize SQLite store; the client only ever
    // sees connection status + policy, never a credential.
    getWhatsAppConfig: () => get('/api/whatsapp/config').then(j) as Promise<WhatsAppConfigData>,
    saveWhatsAppConfig: (body: Partial<WhatsAppConfigSave>) => put('/api/whatsapp/config', body).then(j) as Promise<{ ok: boolean; restart_required: boolean }>,
    // `state` is the live client's pairing state, and it is the only authority on
    // whether a rotating code exists: the endpoint REPORTS pairing rather than
    // starting it (pairing begins inside the channel's own connect()), so a caller
    // that ignores this field renders a wait for a code that will never arrive.
    whatsAppQrStart: () => post('/api/channels/whatsapp/qr/start', {}).then(j) as Promise<{ ok: boolean; state?: string; error?: string }>,
    // `qr_expired` means the newest code is past the life WhatsApp gives it: the
    // panel must clear the image it is showing, not keep the last one up.
    whatsAppQrStatus: () => get('/api/channels/whatsapp/qr/status').then(j) as Promise<{ state: string; qr_data_url: string | null; qr_expired?: boolean; detail: string }>,
    // Two distinguishable successes: a bare `ok` means the device is unlinked and
    // the local session is gone, while `code: 'session_file_kept'` means the device
    // IS unlinked but the store holding its keys survived. A refused logout is an
    // ApiError(502) carrying `code: 'logout_failed'`, the device is still linked
    // there, and the session is kept deliberately so a retry is possible.
    whatsAppUnlink: () => post('/api/channels/whatsapp/unlink', {}).then(j) as Promise<{ ok: boolean; warning?: string; code?: string }>,
    getWhatsAppGroups: () => get('/api/whatsapp/groups').then(j) as Promise<{ groups: { jid: string; name: string }[] }>,
  }

  return { channelConfigs }
}
