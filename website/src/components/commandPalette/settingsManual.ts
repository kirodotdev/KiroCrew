import type { ManualSettingEntry } from './settingsTypes'
import connectionsRegistry from '../../../../src/kiro_crew/connections/registry.json'

/** The registry fields this file reads; the full shape lives in pages/connections/registry.ts. */
type ConnectionsRegistryRow = { slug: string; name: string; auth?: { mode?: string } }

/** Registry id of the Settings → Connections OAuth app part for one
 *  pre-registered provider, or `google` for the Google entry. */
export function connectionsOAuthClientEntryId(slug: string): string {
  return `connections.oauth-client-${slug}`
}

/** The Google products, one entry on the page (pages/connections/connectionsLinks.ts). */
function isGoogleRegistrySlug(slug: string): boolean {
  return slug === 'gmail' || slug.startsWith('google-')
}

/** Rows whose label changed and whose id did not: the id the new label would give, to the
 *  one links, the user guide and the UI index already hold. */
export const KEPT_SETTING_IDS: ReadonlyMap<string, string> = new Map([
  ['developer.who-decides-whether-to-wake', 'developer.which-judge-answers'],
  ['developer.model-at-your-model-provider', 'developer.model-for-the-small-model-judge'],
  ['connections.remember-sign-ins-across-sessions', 'connections.remember-mcp-sign-ins-across-sessions'],
])

/**
 * Hand-curated settings-registry entries (Search Everywhere — Settings
 * provider) for settings the regex extractor cannot see.
 *
 * The extractor only reads the five `Settings*` JSX primitives, so controls
 * built from raw markup — SecurityPanel's radiogroup, its bare `Toggle`, its
 * whole read-only sections — never reach the registry, and the file-level
 * PANEL_TAB_MAP cannot attach the `?section=` param SecurityPanel's
 * list-detail rail needs to mount anything at all.
 *
 * Merge semantics (`mergeManualEntries` in scripts/settingsExtract.ts):
 *  - an entry whose id matches a generated id REPLACES it (used to attach
 *    params the file-level map cannot scope);
 *  - any other entry is appended.
 * Generation validates that ids are unique within this list and that every
 * labelKey/descriptionKey resolves in the English catalogs, and throws
 * otherwise.
 *
 * Contract per entry: entries are KEY-ONLY (the i18n gate forbids English
 * prose literals in hand-written source). Generation resolves `label` (and
 * `description`) from the English catalogs — the registry is an English
 * search corpus — and each SecurityPanel section owner (SecurityPanel*.tsx) carries a
 * `data-setting-label={i18nT('<labelKey>')}` anchor on the section's wrapper
 * so deep-link highlighting (useSettingHighlight) finds the element in any
 * locale.
 */
export const SETTINGS_MANUAL: ManualSettingEntry[] = [
  // The Decisions card's three per-point consent switches.
  //
  // Declared here rather than extracted because the card draws them from ONE component
  // on whichever point's panel is open, labelled from a map keyed by the scope the
  // gateway says that point needs -- so there is no literal label prop for the walker to
  // read. The ids are the ones the flat card's extracted entries carried, so a bookmark
  // or a palette history entry saved against them still resolves.
  //
  // Every one is GOVERNED: each id is also in `settingsSearchCore.DECISIONS_SETTING_IDS`,
  // so a search that KNOWS `capabilities.decisions` is denied offers none of them, and a
  // user with the feature available can still find the switch they are looking for.
  // The hosted provider's API key. It REPLACES the entry extracted from the key field
  // only to anchor the link on that provider's entry in the picker rather than on the
  // field, which is drawn once the reader chooses the entry: the link lands on the
  // entry and highlights it, and opening it is the reader's own pick. Governed, like
  // the three below (`DECISIONS_SETTING_IDS`).
  {
    id: 'developer.jev-api-key',
    labelKey: 'pages.developer.featurePreviewsTab.decisions_api_key_label',
    descriptionKey: 'pages.developer.featurePreviewsTab.decisions_api_key_desc',
    tab: 'developer',
    params: { sub: 'feature-previews' },
    type: 'input',
    occurrence: 1,
    settingId: 'developer.jev-api-key',
  },
  {
    id: 'developer.also-send-tool-call-arguments-so-jev-can-flag-risky-calls',
    labelKey: 'pages.developer.featurePreviewsTab.decisions_tool_args',
    descriptionKey: 'pages.developer.featurePreviewsTab.decisions_tool_args_desc',
    tab: 'developer',
    params: { sub: 'feature-previews' },
    type: 'toggle',
    occurrence: 1,
  },
  {
    id: 'developer.also-send-the-conversation-and-tool-call-inputs-so-jev-can-score-compaction',
    labelKey: 'pages.developer.featurePreviewsTab.decisions_compaction',
    descriptionKey: 'pages.developer.featurePreviewsTab.decisions_compaction_desc',
    tab: 'developer',
    params: { sub: 'feature-previews' },
    type: 'toggle',
    occurrence: 1,
  },
  {
    id: 'developer.also-send-snippets-of-recalled-memories-so-jev-can-drop-the-ones-that-do-not-help',
    labelKey: 'pages.developer.featurePreviewsTab.decisions_memory_text',
    descriptionKey: 'pages.developer.featurePreviewsTab.decisions_memory_text_desc',
    tab: 'developer',
    params: { sub: 'feature-previews' },
    type: 'toggle',
    occurrence: 1,
  },
  {
    // `settingId` is what finds the row, whichever judge is set.
    id: 'developer.also-send-what-a-watching-loop-has-found',
    labelKey: 'pages.developer.featurePreviewsTab.decisions_nudge_evidence',
    // Its own sentence, true for every judge: the row's description follows the judge.
    descriptionKey: 'pages.developer.featurePreviewsTab.decisions_nudge_evidence_search',
    tab: 'developer',
    params: { sub: 'feature-previews' },
    type: 'toggle',
    occurrence: 1,
    settingId: 'developer.also-send-what-a-watching-loop-has-found',
  },
  {
    // Override of the one primitive the extractor DOES see in SecurityPanel:
    // without `section=apps` the deep link lands on the security rail with the
    // toggle's section unmounted, so the highlight silently no-ops.
    id: 'security.trust-every-third-party-app',
    labelKey: 'pages.settings.securityPanel.trustedApps.allow_all_label',
    descriptionKey: 'pages.settings.securityPanel.trustedApps.allow_all_description',
    tab: 'security',
    type: 'toggle',
    occurrence: 1,
    params: { section: 'apps' },
  },
  {
    id: 'security.how-long-auto-approve-stays-on',
    labelKey: 'pages.settings.securityPanel.yolo_duration_title',
    tab: 'security',
    // A radiogroup of duration presets — a button group in all but markup.
    type: 'buttonGroup',
    occurrence: 1,
    params: { section: 'approval' },
    configKey: 'agent.yolo_duration',
  },
  {
    // Same shape as the third-party-apps override above: the toggle lives in
    // the `redaction` rail section, so without `section=redaction` the deep
    // link lands on the security rail with the card unmounted.
    id: 'security.redact-credentials',
    labelKey: 'pages.settings.securityPanel.credential_redaction_toggle',
    descriptionKey: 'pages.settings.securityPanel.credential_redaction_toggle_help',
    tab: 'security',
    type: 'toggle',
    occurrence: 1,
    params: { section: 'redaction' },
  },
  // The two MCP safety switches (SecurityPanelSafetySwitches.tsx): same shape,
  // they live in the `safety` rail section. `configKey` keeps the Advanced
  // page's read-only rows for both keys linked to these controls.
  {
    id: 'security.stop-the-agent-from-editing-its-own-permission-rules',
    labelKey: 'pages.settings.securityPanel.safetySwitches.protect_label',
    descriptionKey: 'pages.settings.securityPanel.safetySwitches.protect_desc',
    tab: 'security',
    type: 'toggle',
    occurrence: 1,
    params: { section: 'safety' },
    configKey: 'mcp.protect_kiro_permission_rules',
  },
  {
    id: 'security.ask-me-before-running-tools-set-to-auto-approve-in-a-tool-server-s-settings',
    labelKey: 'pages.settings.securityPanel.safetySwitches.ask_label',
    descriptionKey: 'pages.settings.securityPanel.safetySwitches.ask_desc',
    tab: 'security',
    type: 'toggle',
    occurrence: 1,
    params: { section: 'safety' },
    configKey: 'mcp.honour_auto_approve',
  },
  // The local-network switch (SecurityPanelBrowser.tsx) lives in the `browser`
  // rail section; without `section=browser` the deep link mounts nothing.
  {
    id: 'security.let-the-agent-s-browser-reach-your-local-network',
    labelKey: 'pages.settings.securityPanel.browserSection.local_network_label',
    descriptionKey: 'pages.settings.securityPanel.browserSection.local_network_desc',
    tab: 'security',
    type: 'toggle',
    occurrence: 1,
    params: { section: 'browser' },
    configKey: 'browser.local_network_access',
  },
  // The review cards for settings files edited outside the dashboard
  // (SecurityPanelConfigPending.tsx). They render in the Security sub-nav's banner,
  // above every section, so any section mounts them: `posture` is the one a bare
  // `/settings/security` opens, which is what the gateway's bell note links to.
  // They mount only after the config-pending read, so `settingId` makes the
  // highlight wait for them.
  {
    id: 'security.config-pending',
    labelKey: 'pages.settings.securityPanel.configPending.nav_dot',
    descriptionKey: 'pages.settings.securityPanel.configPending.search_description',
    tab: 'security',
    type: 'buttonGroup',
    occurrence: 1,
    params: { section: 'posture' },
    settingId: 'security.config-pending',
  },
  // The card for Bots that went missing (SecurityPanelBotsMissing.tsx), in the same
  // banner and with the same wait as the cards above.
  {
    id: 'security.bots-missing',
    labelKey: 'components.notifications.systemNote.bots_missing_title',
    descriptionKey: 'pages.settings.securityPanel.botsMissing.search_description',
    tab: 'security',
    type: 'buttonGroup',
    occurrence: 1,
    params: { section: 'posture' },
    settingId: 'security.bots-missing',
  },
  {
    id: 'security.trust-this-machine-s-tailnet-name',
    labelKey: 'pages.settings.securityPanel.tailnet_title',
    tab: 'security',
    type: 'toggle',
    occurrence: 1,
    params: { section: 'tailnet' },
  },
  {
    id: 'security.denied-commands',
    labelKey: 'pages.settings.securityPanel.denied_commands',
    tab: 'security',
    // The section is a table of per-rule enable switches.
    type: 'toggle',
    occurrence: 1,
    params: { section: 'rules' },
  },
  {
    id: 'security.governance-policy',
    labelKey: 'pages.settings.securityPanel.governance_policy',
    tab: 'security',
    // Read-only viewer of resolved policy scopes; nearest primitive shape is a
    // (disabled) select over enumerated values.
    type: 'select',
    occurrence: 1,
    params: { section: 'governance' },
  },
  {
    id: 'security.live-security-posture',
    labelKey: 'pages.settings.securityPanel.live_security_posture',
    tab: 'security',
    // Status rows with expandable disclosures; toggling a row open is the only
    // interaction, so 'toggle' is the closest primitive.
    type: 'toggle',
    occurrence: 1,
    params: { section: 'posture' },
  },
  {
    // Add-a-custom-deny-pattern card: a create-form composite (pattern + note
    // inputs + Add button) with no primitive shape, distinct from the built-in
    // rules table the section-level 'security.denied-commands' entry covers.
    id: 'security.your-custom-denies',
    labelKey: 'pages.settings.securityPanel.your_custom_denies',
    descriptionKey: 'pages.settings.securityPanel.add_your_own_deny_patterns_python_compatible_reg',
    tab: 'security',
    type: 'input',
    occurrence: 1,
    params: { section: 'rules' },
  },
  {
    // One entry covers both mutually-styled channel switchers (desktop shell
    // updater and gateway install) — same catalog label, same tab, and the
    // SegmentedControl they render as has no primitive shape.
    id: 'about.update-channel',
    labelKey: 'pages.settings.aboutPanel.update_channel',
    tab: 'about',
    type: 'buttonGroup',
    occurrence: 1,
  },
  {
    // About itself, so "version" or "about" finds the page. The anchor is the
    // install card's version chip (`data-setting-label` in AboutPanel.tsx).
    id: 'about.version',
    labelKey: 'pages.settings.aboutPanel.version_label',
    descriptionKey: 'settings.tabs.about.description',
    tab: 'about',
    // Read-only; no primitive fits, and the type only steers the icon.
    type: 'select',
    occurrence: 1,
  },
  {
    // The release notes section at the foot of About (ReleasesPanel.tsx carries
    // the `data-setting-label` anchor). `release=notes` scrolls to and focuses it.
    id: 'about.release-notes',
    labelKey: 'pages.settings.releases.section_label',
    tab: 'about',
    type: 'select',
    occurrence: 1,
    params: { release: 'notes' },
  },
  {
    // Per-channel notification mute + priority overrides: rows are fetched at
    // runtime (channel names are data), so one entry covers the Sources card.
    id: 'notifications.sources',
    params: { sub: 'sources' },
    labelKey: 'pages.settings.notificationsPanel.sources',
    descriptionKey: 'pages.settings.notificationsPanel.mute_notification_sources_or_override_their_prio',
    tab: 'notifications',
    type: 'toggle',
    occurrence: 1,
  },
  {
    // Range slider — no slider primitive exists; stepper is the nearest shape.
    id: 'notifications.volume',
    params: { sub: 'sound' },
    labelKey: 'pages.settings.notificationsPanel.volume',
    tab: 'notifications',
    type: 'stepper',
    occurrence: 1,
  },
  // Per-category sound selects render inside CATEGORY_ROWS.map with
  // label={i18nT(CATEGORY_LABEL_KEY[cat])} — a dynamic expression the extractor
  // skips. The category set is a closed union, so each row is indexed here as an
  // explicit entry (literal keys, not a template: the i18n added-lines gate
  // cannot statically verify a computed key). Highlighting works because
  // SettingsSelect renders the resolved label as its own data-setting-label.
  {
    id: 'notifications.sound-category-all',
    params: { sub: 'percategory' },
    labelKey: 'pages.settings.notificationsPanel.category_all',
    descriptionKey: 'pages.settings.notificationsPanel.category_all_description',
    tab: 'notifications',
    type: 'select',
    occurrence: 1,
  },
  {
    id: 'notifications.sound-category-turn',
    params: { sub: 'percategory' },
    labelKey: 'pages.settings.notificationsPanel.category_turn',
    descriptionKey: 'pages.settings.notificationsPanel.category_turn_description',
    tab: 'notifications',
    type: 'select',
    occurrence: 1,
  },
  {
    id: 'notifications.sound-category-dictation',
    params: { sub: 'percategory' },
    labelKey: 'pages.settings.notificationsPanel.category_dictation',
    descriptionKey: 'pages.settings.notificationsPanel.category_dictation_description',
    tab: 'notifications',
    type: 'select',
    occurrence: 1,
  },
  {
    id: 'notifications.sound-category-cron',
    params: { sub: 'percategory' },
    labelKey: 'pages.settings.notificationsPanel.category_cron',
    descriptionKey: 'pages.settings.notificationsPanel.category_cron_description',
    tab: 'notifications',
    type: 'select',
    occurrence: 1,
  },
  {
    id: 'notifications.sound-category-approval',
    params: { sub: 'percategory' },
    labelKey: 'pages.settings.notificationsPanel.category_approval',
    descriptionKey: 'pages.settings.notificationsPanel.category_approval_description',
    tab: 'notifications',
    type: 'select',
    occurrence: 1,
  },
  {
    id: 'notifications.sound-category-hook',
    params: { sub: 'percategory' },
    labelKey: 'pages.settings.notificationsPanel.category_hook',
    descriptionKey: 'pages.settings.notificationsPanel.category_hook_description',
    tab: 'notifications',
    type: 'select',
    occurrence: 1,
  },
  {
    id: 'notifications.sound-category-heartbeat',
    params: { sub: 'percategory' },
    labelKey: 'pages.settings.notificationsPanel.category_heartbeat',
    descriptionKey: 'pages.settings.notificationsPanel.category_heartbeat_description',
    tab: 'notifications',
    type: 'select',
    occurrence: 1,
  },
  {
    id: 'notifications.sound-category-subagent',
    params: { sub: 'percategory' },
    labelKey: 'pages.settings.notificationsPanel.category_subagent',
    descriptionKey: 'pages.settings.notificationsPanel.category_subagent_description',
    tab: 'notifications',
    type: 'select',
    occurrence: 1,
  },
  {
    id: 'notifications.sound-category-taskrunner',
    params: { sub: 'percategory' },
    labelKey: 'pages.settings.notificationsPanel.category_taskrunner',
    descriptionKey: 'pages.settings.notificationsPanel.category_taskrunner_description',
    tab: 'notifications',
    type: 'select',
    occurrence: 1,
  },
  {
    id: 'notifications.sound-category-agent',
    params: { sub: 'percategory' },
    labelKey: 'pages.settings.notificationsPanel.category_agent',
    descriptionKey: 'pages.settings.notificationsPanel.category_agent_description',
    tab: 'notifications',
    type: 'select',
    occurrence: 1,
  },
  {
    id: 'notifications.sound-category-skills',
    params: { sub: 'percategory' },
    labelKey: 'pages.settings.notificationsPanel.category_skills',
    descriptionKey: 'pages.settings.notificationsPanel.category_skills_description',
    tab: 'notifications',
    type: 'select',
    occurrence: 1,
  },
  {
    // Color-dot swatch row — circular color buttons don't fit
    // SettingsButtonGroup's text-button pattern (comment at the render site).
    id: 'chat.default-for-new-sessions',
    params: { sub: 'sessions' },
    labelKey: 'pages.settings.displayPanel.default_for_new_sessions',
    descriptionKey: 'pages.settings.displayPanel.none_auto_cycle_or_pick_a_fixed_color',
    tab: 'chat',
    type: 'buttonGroup',
    occurrence: 1,
  },
  {
    // The color theme chips on Display > Appearance -- a grid of radio chips,
    // the same picker as the first-run look step, so no Settings primitive fits.
    id: 'display.theme',
    params: { sub: 'appearance' },
    labelKey: 'pages.settings.displayPanel.theme',
    descriptionKey: 'pages.settings.displayPanel.select_a_theme_for_the_dashboard',
    tab: 'display',
    type: 'buttonGroup',
    occurrence: 1,
  },
  {
    // One-way enable action on the disabled-state gate card (writes
    // instances.enabled); not a toggle row, so no primitive fits.
    id: 'instances.enable-remote-crew-management',
    labelKey: 'pages.settings.instancesPanel.enable_remote_crew_management',
    tab: 'instances',
    type: 'toggle',
    occurrence: 1,
    configKey: 'instances.enabled',
  },
  {
    // RemoteControlCard draws its on/off state from raw markup (no Settings
    // primitive), so the extractor never sees it.
    id: 'instances.remote-control',
    labelKey: 'pages.settings.remoteControlCard.title',
    tab: 'instances',
    type: 'toggle',
    occurrence: 1,
    settingId: 'instances.remote-control',
  },
  {
    // The phone card is raw markup too; both of its forms carry this id.
    // find_ui names it in every build, on purpose: its index is one file shipped to
    // all of them. Where suppressOverviewBuiltin removes the card, its link opens
    // Remote Crew without it; the dashboard's own searches withhold the entry there.
    id: 'instances.phone-access',
    labelKey: 'components.tailnetMobile.card_title',
    tab: 'instances',
    type: 'buttonGroup',
    occurrence: 1,
    settingId: 'instances.phone-access',
  },
  // BotChannelPanel's SecretFields take their labels from each channel's spec, so the
  // extractor never sees them; each spec passes a literal catalog key, indexed here.
  {
    id: 'channels.discord-bot-token',
    labelKey: 'pages.settings.discordPanel.token_label',
    descriptionKey: 'pages.settings.discordPanel.token_description',
    tab: 'channels',
    type: 'input',
    occurrence: 1,
    params: { channel: 'discord' },
  },
  {
    id: 'channels.telegram-bot-token',
    labelKey: 'pages.settings.telegramPanel.token_label',
    descriptionKey: 'pages.settings.telegramPanel.token_description',
    tab: 'channels',
    type: 'input',
    occurrence: 1,
    params: { channel: 'telegram' },
  },
  {
    id: 'channels.wecom-bot-id',
    labelKey: 'pages.settings.weComPanel.bot_id_label',
    descriptionKey: 'pages.settings.weComPanel.bot_id_description',
    tab: 'channels',
    type: 'input',
    occurrence: 1,
    params: { channel: 'wecom' },
  },
  {
    id: 'channels.wecom-bot-secret',
    labelKey: 'pages.settings.weComPanel.token_label',
    descriptionKey: 'pages.settings.weComPanel.token_description',
    tab: 'channels',
    type: 'input',
    occurrence: 1,
    params: { channel: 'wecom' },
  },
  {
    // Managed credential slots are server-provided, so the shared SecretField
    // label is dynamic at extraction time. These entries index the two fixed
    // integration labels and highlight the matching runtime SecretField.
    // SecretsPanel opens the slot's
    // pane for these ids itself (SEARCH_PANE_KINDS): the vault's names are not
    // a fixed sub-page list the UI index could carry.
    id: 'secrets.wakatime-api-key',
    labelKey: 'settings.secrets.wakatime_api_key_label',
    descriptionKey: 'settings.secrets.wakatime_api_key_description',
    tab: 'secrets',
    type: 'input',
    occurrence: 1,
  },
  {
    id: 'secrets.jira-api-token',
    labelKey: 'settings.secrets.jira_api_token_label',
    descriptionKey: 'settings.secrets.jira_api_token_description',
    tab: 'secrets',
    type: 'input',
    occurrence: 1,
  },
  // BotChannelPanel's SecretFields take their labels from the channel's spec, so the
  // extractor never sees them; FeishuPanel's spec passes literal catalog keys.
  {
    id: 'channels.feishu-app-id',
    labelKey: 'pages.settings.feishuPanel.app_id_label',
    descriptionKey: 'pages.settings.feishuPanel.app_id_description',
    tab: 'channels',
    type: 'input',
    occurrence: 1,
    params: { channel: 'feishu' },
  },
  {
    id: 'channels.feishu-app-secret',
    labelKey: 'pages.settings.feishuPanel.app_secret_label',
    descriptionKey: 'pages.settings.feishuPanel.app_secret_description',
    tab: 'channels',
    type: 'input',
    occurrence: 1,
    params: { channel: 'feishu' },
  },
  // The Kiro sign-in card on Kiro account, where Sign out and Switch account
  // live. It is built from raw markup the extractor never sees. `settingId` is
  // the card's `data-setting-id`: the highlight waits for it while the card's
  // lazy chunk loads (`KIRO_SIGN_IN_SETTING_ID` in pages/developer/kiroSignInLink.ts).
  {
    id: 'kiro-account.kiro-sign-in',
    labelKey: 'pages.developer.kiroSignInCard.search_label',
    descriptionKey: 'pages.developer.kiroSignInCard.search_description',
    tab: 'kiro-account',
    type: 'buttonGroup',
    occurrence: 1,
    settingId: 'kiro-sign-in',
  },
  // Settings → Memory's Pinned memory switch sits on the Memory page's inner
  // Settings tab, built from a bare Toggle the extractor never sees. `focus`
  // opens that tab (MEMORY_FOCUS_SETTINGS in pages/overview/MemoryTab.tsx), and
  // the row's `data-setting-key` is the highlight's anchor.
  {
    id: 'memory.pinned-memory',
    labelKey: 'pages.overview.memoryTab.pinned_memory',
    descriptionKey: 'pages.overview.memoryTab.pinned_memory_help',
    tab: 'memory',
    params: { focus: 'settings' },
    type: 'toggle',
    occurrence: 1,
    configKey: 'memory.pinned_memory',
  },
  // Settings → General's two import sections (ImportPanel.tsx): the agent import
  // button and the Back up & restore configuration card PortabilityTab draws.
  // Buttons, no setting, so the extractor never sees them. ImportPanel carries
  // both `data-setting-label` anchors.
  {
    id: 'general.import-from-another-agent',
    labelKey: 'pages.settings.importPanel.import_from_another_agent',
    tab: 'general',
    type: 'buttonGroup',
    occurrence: 1,
  },
  {
    id: 'general.back-up-restore-configuration',
    labelKey: 'pages.settings.importPanel.back_up_restore_configuration',
    tab: 'general',
    type: 'buttonGroup',
    occurrence: 1,
  },
  // Settings → Connections & MCP's two pages, so a search for the page itself
  // finds it. Each `settingId` is the page's heading (ConnectionsMcpPanel.tsx).
  {
    id: 'connections.connections',
    labelKey: 'pages.connectionsPage.connections',
    tab: 'connections',
    params: { sub: 'connections' },
    type: 'buttonGroup',
    occurrence: 1,
    settingId: 'connections.connections',
  },
  {
    id: 'connections.mcp-servers',
    labelKey: 'nav.mcp_servers',
    descriptionKey: 'pages.capabilitiesPage.mcp_servers_description',
    tab: 'connections',
    params: { sub: 'mcp-servers' },
    type: 'buttonGroup',
    occurrence: 1,
    settingId: 'connections.mcp-servers',
  },
  // Its Connections page opens one OAuth app part per PRE-REGISTERED registry
  // provider, so the parts are data, not JSX the extractor can see. Derive an
  // entry per provider from the registry itself. A hit opens that card's part
  // (ConnectionsPage reads the highlight), and `settingId` is what lets the
  // highlight wait for it to mount after its async fetch instead of
  // substituting a same-label field on another provider's card. `labelSuffix`
  // carries the provider name so search finds "OAuth app — GitHub". The six
  // Google products share one part, so they are one "OAuth app — Google".
  ...(connectionsRegistry as ConnectionsRegistryRow[])
    .filter(provider => provider.auth?.mode === 'preregistered' && !isGoogleRegistrySlug(provider.slug))
    .map<ManualSettingEntry>(provider => ({
      id: connectionsOAuthClientEntryId(provider.slug),
      labelKey: 'pages.settings.connectionsPanel.oauth_app',
      labelSuffix: provider.name,
      descriptionKey: 'pages.settings.connectionsPanel.oauth_app_search_description',
      tab: 'connections',
      params: { sub: 'connections' },
      type: 'input',
      occurrence: 1,
      settingId: `connections-oauth-client-${provider.slug}`,
    })),
  {
    id: connectionsOAuthClientEntryId('google'),
    labelKey: 'pages.settings.connectionsPanel.oauth_app',
    labelSuffix: 'Google',
    descriptionKey: 'pages.settings.connectionsPanel.oauth_app_google',
    tab: 'connections',
    params: { sub: 'connections' },
    type: 'input',
    occurrence: 1,
    settingId: 'connections-oauth-client-google',
  },
  // Settings → Agent's Subagent Settings and Pre-started Sessions cards
  // (AgentRunSettings in pages/overview/KiroCrewCfgTab.tsx). They are drawn from
  // raw inputs and the tab's own CfgNumber and CfgSelect rows, not the Settings*
  // primitives the extractor reads. The cards mount after a lazy import and the
  // config read, so `settingId` makes the highlight wait for each row's anchor.
  {
    id: 'agent.max-concurrent-subagents',
    labelKey: 'pages.overview.kiroCrewCfgTab.max_concurrent_subagents',
    tab: 'agent',
    type: 'input',
    occurrence: 1,
    configKey: 'agent.max_subagents',
    settingId: 'agent.max-concurrent-subagents',
  },
  {
    id: 'agent.kept-ready',
    labelKey: 'pages.overview.kiroCrewCfgTab.pool_size',
    descriptionKey: 'pages.overview.kiroCrewCfgTab.number_of_pre_spawned_processes_0_disables',
    tab: 'agent',
    type: 'input',
    occurrence: 1,
    configKey: 'session.pool_size',
    settingId: 'agent.kept-ready',
  },
  {
    id: 'agent.uses-bot',
    labelKey: 'pages.overview.kiroCrewCfgTab.pool_agent',
    descriptionKey: 'pages.overview.kiroCrewCfgTab.agent_for_pool_processes_empty_uses_default_agent',
    tab: 'agent',
    type: 'select',
    occurrence: 1,
    configKey: 'session.pool_agent',
    settingId: 'agent.uses-bot',
  },
  {
    id: 'agent.retire-after',
    labelKey: 'pages.overview.kiroCrewCfgTab.pool_ttl',
    descriptionKey: 'pages.overview.kiroCrewCfgTab.max_age_for_pooled_processes_0_disables_expiry',
    tab: 'agent',
    type: 'input',
    occurrence: 1,
    configKey: 'session.pool_ttl_secs',
    settingId: 'agent.retire-after',
  },
]
