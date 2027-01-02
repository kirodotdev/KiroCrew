/**
 * Deep-link ids and anchors other modules link to Settings with, in a module
 * of their own: a link names a row without loading the highlight hook or the
 * settings registry it reads (`useSettingHighlight.ts` re-exports them).
 */

/**
 * Deep-link target for the "Default Model" row in Settings → Chat.
 *
 * Registry ids are derived from the setting's LABEL, so renaming that row
 * silently breaks any hard-coded link. Callers (the in-session model picker)
 * import this constant instead of inlining the string, and
 * `ModelEffortDropdown.defaultLink.test.tsx` asserts it still resolves in
 * SETTINGS_REGISTRY — so a rename fails a test instead of shipping a dead link.
 */
export const SETTINGS_DEFAULT_MODEL_ID = 'chat.default-model'

/**
 * Deep-link target for the Turn Time Limit row in Settings → Chat → Advanced,
 * the field a `turn_timeout` error row links to. Keyed on the config path the
 * row writes, not its label, so rewording the label cannot break the link.
 */
export const SETTINGS_TURN_TIME_LIMIT_KEY = 'agent.chat_turn_timeout_secs'
export const SETTINGS_TURN_TIME_LIMIT_HIGHLIGHT = `key:${SETTINGS_TURN_TIME_LIMIT_KEY}`

/**
 * `data-setting-key` anchor of the Kiro sign-in card on Settings → Kiro
 * account, the target of the chat error row's "Sign in to Kiro" link
 * (`KIRO_SIGN_IN_PATH` in `pages/developer/kiroSignInLink.ts`). A pseudo key,
 * not a config path: nothing reads it as a setting. Declared HERE, beside the
 * other deep-link ids, because the hook has to know it: the card mounts LATE
 * (its tab loads it as a lazy chunk), so
 * the probe waits for this anchor the way it waits for a declared UI identity
 * instead of stripping it as unknown on the first tick. Every other `key:`
 * value with no registry entry and no element is still stripped at once, so
 * a typo cannot leave a dangling `?highlight=` in the URL.
 */
export const KIRO_SIGN_IN_HIGHLIGHT_ANCHOR = 'kiro-sign-in'
/** `data-setting-key` of the Default crewmate row on Developer → Config
 *  (`KiroCrewCfgTab`), the one control that changes which crewmate a new
 *  session starts as. The Crewmates roster's `default` badge links here. */
export const DEFAULT_CREWMATE_HIGHLIGHT_ANCHOR = 'default-crewmate'
/** `data-setting-key` of the Sandbox select on Developer → Config
 *  (`KiroCrewCfgTab`), keyed on the config path it writes. Settings → Session
 *  Environments links here when the strict tier withholds git logins. */
export const AGENT_SANDBOX_HIGHLIGHT_ANCHOR = 'agent.sandbox'
/** `data-setting-key` of the screenshots switch in the desktop agent's setup on
 *  Settings → Computer Use (`DesktopAgentCard`). Settings search leaves that card
 *  out, so it has no registry id. The chat's live card links here. */
export const DESKTOP_AGENT_SCREENSHOTS_HIGHLIGHT_ANCHOR = 'desktop-agent-screenshots'
/** `data-setting-key` of the setup status on Settings → Computer Use
 *  (`ComputerUseSetupStatus`): what is missing, and the step for it. The chat's live
 *  card links here while Kiro Crew may not record the screen. */
export const COMPUTER_USE_STATUS_HIGHLIGHT_ANCHOR = 'computer-use-status'

/**
 * Legacy highlight-id migrations. Registry ids are `<tab>.<kebab-label>`, so
 * they shift when a tab or label is renamed; bookmarks and palette history
 * keep the old ids. Map old → new here instead of letting the link silently
 * lose its highlight.
 *
 * - `slack.*`: the Slack tab collapsed into the Channels tab (nav regroup).
 * - `voice.aws-*`: labels gained (Transcribe)/(Polly) qualifiers, replacing
 *   the positional `-2` disambiguation suffix. The Polly pair then shifted
 *   again when the qualifier was corrected to the service's real name,
 *   Amazon Polly, so BOTH the positional id and the short-form id have to
 *   land on the current one.
 *
 * The gateway reads the same table (`formerIds` in the packaged settings registry)
 * for a `/go/setting/<id>` link that it opens without the dashboard.
 *
 * No key may be an id a row has now (an older label can produce an id a later
 * row takes, as `chat.fallback-model` did): that row's links would land on
 * another one. `settingHighlightAliases.test.ts` pins it over every key.
 */
export const LEGACY_ID_EXACT: Record<string, string> = {
  // The preview switch became the one switch for every webhook on Settings > Webhooks.
  'developer.webhooks': 'webhooks.accept-webhooks',
  // The loops switch is named as the Loop popover names loops.
  'developer.keep-a-chat-s-loop-check-ins-running-through-a-restart': 'developer.keep-a-chat-s-loops-running-through-a-restart',
  'voice.aws-profile': 'voice.aws-profile-transcribe',
  'voice.aws-region': 'voice.aws-region-transcribe',
  'voice.aws-profile-2': 'voice.aws-profile-amazon-polly',
  'voice.aws-region-2': 'voice.aws-region-amazon-polly',
  'voice.aws-profile-polly': 'voice.aws-profile-amazon-polly',
  'voice.aws-region-polly': 'voice.aws-region-amazon-polly',
  // Computer Use and Voice rows renamed so that the name needs no explanation. The
  // spoken-reply Voice and Speed rows, one pair per provider, became one row each.
  'computer-use.max-tree-nodes': 'computer-use.controls-read-per-window',
  'computer-use.attach-screenshots': 'computer-use.automatic-screenshots-in-chats',
  'voice.streaming': 'voice.show-words-while-i-speak',
  'voice.slide-up-and-right-to-send': 'voice.slide-to-send-on-the-phone',
  'voice.dictation-panel': 'voice.animation-while-recording',
  'voice.voice-2': 'voice.voice',
  'voice.speed-2': 'voice.speed',
  // The pin toggle's label moved from "prompt" to "turn" vocabulary, shifting
  // the derived id with it.
  'chat.pin-the-latest-prompt': 'chat.pin-the-latest-turn',
  // Reply threads left Developer > Feature previews for Chat > Transcript. The two
  // older ids carry the names a Bot had before.
  'developer.reply-threads-on-crewmate-chat-messages': 'chat.reply-threads-on-bot-chat-messages',
  'developer.reply-threads-on-mate-chat-messages': 'chat.reply-threads-on-bot-chat-messages',
  'developer.reply-threads-on-bot-chat-messages': 'chat.reply-threads-on-bot-chat-messages',
  // Link peeks moved with it.
  'developer.link-peeks': 'chat.link-peeks',
  // The app access switches left it for Security > Third-party apps.
  'developer.app-browser-access': 'security.app-browser-access',
  'developer.let-installed-apps-chat-with-your-bots': 'security.let-installed-apps-chat-with-your-bots',
  'developer.agent-harness-per-mate': 'developer.agent-harness-per-bot',
  // The peer-session card ("Remote instance sessions", then "Remote crew
  // sessions") folded into "Chat on a crew": one switch now holds both halves.
  'developer.remote-instance-sessions': 'developer.chat-on-a-crew',
  'developer.remote-crew-sessions': 'developer.chat-on-a-crew',
  // The About tab's earlier update switches, folded into "Update overnight".
  'about.auto-update-on-restart': 'about.update-overnight',
  'about.update-notifications': 'about.update-overnight',
  'about.install-app-updates-automatically': 'about.update-overnight',
  'about.update-the-gateway-automatically': 'about.update-overnight',
  // WeChat's access select took WhatsApp's "agent" wording in place of "bot".
  'channels.who-can-message-the-bot-wechat': 'channels.who-can-message-the-agent-wechat',
  // The Crew-owned sign-in preview covers every MCP server, not only GitHub.
  'developer.github-sign-in-by-kiro-crew': 'developer.mcp-sign-in-by-kiro-crew',
  // The six Google products' OAuth apps became one Google entry.
  'connections.oauth-client-gmail': 'connections.oauth-client-google',
  'connections.oauth-client-google-drive': 'connections.oauth-client-google',
  'connections.oauth-client-google-calendar': 'connections.oauth-client-google',
  'connections.oauth-client-google-sheets': 'connections.oauth-client-google',
  'connections.oauth-client-google-docs': 'connections.oauth-client-google',
  'connections.oauth-client-google-slides': 'connections.oauth-client-google',
  // The Decisions card dropped the provider name from its title, shifting the
  // derived id with it.
  'developer.decisions-jev': 'developer.decisions',
  // The banner switch is labelled by when it fires.
  'notifications.show-a-banner-for-new-notifications': 'notifications.show-a-banner-while-this-window-is-open',
  // The notification feedback switch is labelled by the choices it offers.
  'notifications.learn-when-to-ping-from-my-answers': 'notifications.let-me-choose-how-bots-notify-me',
  // The engine-memory switch is labelled by the product name, Kiro Memory.
  'agent.orchestrator-memory': 'agent.kiro-memory',
  // The Kiro sign-in card left the Agent Harness tab for a Kiro account tab.
  'agent.kiro-sign-in': 'kiro-account.kiro-sign-in',
  // The engine switch left Developer > Feature previews for the KAS row on
  // Agent Harness, as a two-way choice.
  'developer.run-kas-on-kiro-crew-s-own-engine': 'agent.engine',
  // Display's View page split: these rows moved to General.
  'display.language': 'general.language',
  'display.touch-screen-layout': 'general.touch-screen-layout',
  'display.show-search-in-the-top-bar': 'general.show-search-in-the-top-bar',
  'display.reopen-where-i-left-off': 'general.reopen-where-i-left-off',
  'display.reverse-trackpad-swipe': 'general.reverse-trackpad-swipe',
  'display.use-command-bar': 'general.use-command-bar',
  'display.explore': 'general.explore',
  'display.keep-running-in-the-background-after-closing-the-window':
    'general.keep-running-in-the-background-after-closing-the-window',
  'display.show-tray-icon': 'general.show-tray-icon',
  'display.minimize-to-tray': 'general.minimize-to-tray',
  // The session-tab switch covers a new chat too, so its label no longer names
  // the sidebar.
  'chat.open-sidebar-sessions-in-a-session-tab': 'chat.open-sessions-in-their-own-tab',
  // Chat or CLI moved to Chat > Transcript.
  'display.interface': 'chat.interface',
  // Display's Sidebar colors page moved to the foot of Chat > Sessions.
  'display.palette': 'chat.palette',
  'display.intensity': 'chat.intensity',
  'display.display-mode': 'chat.display-mode',
  'display.color-the-thread-header': 'chat.color-the-thread-header',
  'display.highlight-recent-sessions': 'chat.highlight-recent-sessions',
  'display.default-for-new-sessions': 'chat.default-for-new-sessions',
  'display.show-unread-dot-on-session-cards': 'chat.show-unread-dot-on-session-cards',
  'display.show-linked-items-expanded-on-session-cards': 'chat.show-linked-items-expanded-on-session-cards',
  // The engine previews name the engine Kiro Agent, not KAS (#55499).
  // Background jobs left Feature previews; their Auto background switch is in
  // Chat > Advanced now.
  'developer.kas-background-jobs': 'chat.move-long-commands-to-the-background-automatically',
  'developer.kiro-agent-background-jobs': 'chat.move-long-commands-to-the-background-automatically',
  'developer.move-long-commands-to-the-background-automatically': 'chat.move-long-commands-to-the-background-automatically',
  'developer.summarize-long-kiro-agent-chats-ahead-of-time': 'chat.compact-long-chats-in-the-background',
  'developer.kas-sub-agents': 'developer.kiro-agent-sub-agents',
}
