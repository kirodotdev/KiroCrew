/**
 * Settings registry extractor (Search Everywhere — Settings provider).
 *
 * Parses `src/pages/settings/*.tsx` for JSX usages of settings primitives
 * (SettingsToggle, SettingsSelect, SettingsMultiSelect, SettingsInput,
 * SettingsStepper, SettingsButtonGroup) and extracts label + description (the
 * row's always-visible help) + hint (the text behind its info tip) + primitive
 * type. The two help fields stay apart so no reader quotes tip prose as on-row
 * copy.
 *
 * A label/description is read from EITHER form:
 *   - a string literal          `label="Zoom Level"`
 *   - a translation call        `label={t('settings.display.language.label')}`
 *   - a conditional pair        `label={flag ? t('variant') : t('plain')}` (a label or
 *     hint only), read as its plain (else) key: the row's own text, which the
 *     variant only rewords
 *   - a conditional hint        `hint={flag ? undefined : t('plain')}` (a hint only),
 *     read as its plain (else) key: the tip the row shows outside that condition
 *
 * The `t()` form is resolved against `src/i18n/locales/en.json`, so the
 * generated registry keeps holding real English text for command-palette
 * search. Its catalog key is retained separately so deep-link highlighting can
 * match the label rendered in the user's active locale.
 *
 * Search is indexed in English on purpose: `SETTINGS_REGISTRY` is generated at
 * build time and cannot vary per user language. Localizing it would mean
 * generating one registry per language and selecting at runtime — deliberately
 * out of scope, and tracked as a follow-up rather than half-built here.
 *
 * Used by:
 *  - `scripts/gen-settings-registry.mjs` (gen script)
 *  - vitest anti-stale guard test
 */

import * as fs from 'fs'
import * as path from 'path'
import { fileURLToPath } from 'url'
import { KEPT_SETTING_IDS, SETTINGS_MANUAL } from '../src/components/commandPalette/settingsManual'
import { SETTINGS_KEYWORDS } from '../src/components/commandPalette/settingsKeywords'
import { settingsRoute } from '../src/components/commandPalette/settingsRoute'
import { isLinkGuidableSetting } from '../src/guide/guideLinkRule'
import { LEGACY_ID_EXACT } from '../src/hooks/settingHighlightIds'
import type { ManualSettingEntry, SettingEntry, SettingPrimitiveType } from '../src/components/commandPalette/settingsTypes'

export type { SettingEntry, SettingPrimitiveType }

/** This module's directory, from `import.meta.url` so an ES-module runner (the
 *  find_ui generator's in-memory freshness check) can load it as well as
 *  vite-node and vitest. */
const HERE = path.dirname(fileURLToPath(import.meta.url))

/** English catalogs, in load order (manual wins) — mirrors `src/i18n/enCatalog.ts`. */
const EN_CATALOG_PATHS = [
  path.resolve(HERE, '../src/i18n/locales/en.json'),
  path.resolve(HERE, '../src/i18n/locales/en.manual.json'),
]

/** Flatten a nested catalog into dotted leaf paths, matching i18next lookup. */
function flattenCatalog(obj: unknown, prefix = ''): Record<string, string> {
  const out: Record<string, string> = {}
  if (obj === null || typeof obj !== 'object') return out
  for (const [key, value] of Object.entries(obj as Record<string, unknown>)) {
    const dotted = prefix ? `${prefix}.${key}` : key
    if (value !== null && typeof value === 'object') {
      Object.assign(out, flattenCatalog(value, dotted))
    } else {
      out[dotted] = String(value)
    }
  }
  return out
}

/** Lazily-read, memoized English catalog (flattened). */
let enCatalog: Record<string, string> | null = null

function getEnCatalog(): Record<string, string> {
  if (enCatalog === null) {
    const merged: Record<string, string> = {}
    for (const file of EN_CATALOG_PATHS) {
      try {
        Object.assign(merged, flattenCatalog(JSON.parse(fs.readFileSync(file, 'utf-8'))))
      } catch {
        // Missing/malformed catalog: degrade to literal-only extraction rather
        // than failing the build. A genuinely missing key is caught by the
        // anti-stale guard test, which compares against the committed registry.
      }
    }
    enCatalog = merged
  }
  return enCatalog
}

/** Reset the memoized catalog. Test-only seam. */
export function __resetCatalogCache(): void {
  enCatalog = null
}

/** Panel file → tab key mapping (derived from SettingsPage.tsx switch).
 *  Only panels that actually render inside a Settings tab are mapped — the
 *  fork is KiroACP-only and de-Amazoned, so upstream's Provider / Secretary /
 *  Sync / TaskKeeper panels are absent.
 *
 *  Entries may carry `params` — extra query params the deep link needs for
 *  the panel to actually mount (the Channels tab is a list-detail view, so
 *  its panels need `channel=<key>`).
 *
 *  A panel may also map to SEVERAL targets. BotChannelPanel.tsx renders the
 *  same labels for multiple channels, so it emits one entry per channel per
 *  primitive. Each target's `labelSuffix` is appended to the label — and
 *  therefore the id — of entries that carry a labelKey, keeping the four
 *  otherwise-identical search results distinguishable. A literal-label entry
 *  keeps its label untouched: highlighting matches the RENDERED text via
 *  `data-setting-label`, and only a labelKey entry re-resolves the
 *  un-suffixed catalog string at highlight time (useSettingHighlight). */
type PanelTargetSingle = string | { tab: string; params?: Record<string, string>; labelSuffix?: string }
type PanelTarget = PanelTargetSingle | PanelTargetSingle[]

/** The Settings > Developer page the opt-in switches render on. */
const DEVELOPER_PREVIEWS: PanelTargetSingle = { tab: 'developer', params: { sub: 'feature-previews' } }

/** Exported for the coverage gate (settingsCoverage.test.ts): a panel file
 *  that renders Settings* primitives but is absent from this map is silently
 *  dropped from search, so the gate cross-checks every panel file against it. */

export const PANEL_TAB_MAP: Record<string, PanelTarget> = {
  'OverviewPanel.tsx': 'overview',
  'ChatPanel.tsx': 'chat',
  'VoicePanel.tsx': 'voice',
  'DisplayPanel.tsx': 'display',
  // The theme's per-part Experience toggles, mounted by DisplayPanel's Appearance page.
  'ThemeExperienceSettings.tsx': { tab: 'display', params: { sub: 'appearance' } },
  // Scheduled mode's method choice and location, mounted by DisplayPanel's Appearance page.
  'ThemeScheduleMethodSetting.tsx': { tab: 'display', params: { sub: 'appearance' } },
  // Task Runner's switch, mounted by DisplayPanel's Sidebar page.
  'TaskRunnerSetting.tsx': { tab: 'display', params: { sub: 'dock' } },
  // Channels' switch, mounted by DisplayPanel's Sidebar page. Drawn only while Channels
  // is on, so a search offers it only then (`settingEntryOffered`).
  'ChannelsSetting.tsx': { tab: 'display', params: { sub: 'dock' } },
  // Settings > General: language, the top bar, the command bar, the desktop window.
  'GeneralSettings.tsx': 'general',
  // The Touch screen layout choice, mounted by GeneralSettings. Drawn only on a
  // touch-first device, so a search offers it only there (`settingEntryOffered`).
  'TouchLayoutSetting.tsx': 'general',
  // The Agent data and Back up & restore configuration sections below GeneralSettings.
  // Buttons only; mapped so their manual entries (`general.import-from-another-agent`,
  // `general.back-up-restore-configuration`) stay anchored to their source.
  'ImportPanel.tsx': 'general',
  // Session colors and session cards, mounted at the foot of Chat > Sessions.
  'SessionColorsSettings.tsx': { tab: 'chat', params: { sub: 'sessions' } },
  // The Bots page's keep-the-roster-open switch, mounted by DisplayPanel's Sidebar page.
  'BrowserPanel.tsx': 'browser',
  // The two pages of Connections & MCP: it draws their names, where a search for
  // either page lands (`connections.connections`, `connections.mcp-servers`).
  'ConnectionsMcpPanel.tsx': 'connections',
  // The Browser tab's sections (RFC browser-live-harness section 8), each mounted
  // by BrowserPanel: the live-view and Advanced controls, and the Preview tab's
  // origin list. Mapped with it so a control any of them gains stays indexed.
  'BrowserCredentialDomains.tsx': 'browser',
  'BrowserLiveSection.tsx': 'browser',
  'BrowserLocalOrigins.tsx': 'browser',
  // The Browser tab's managed-browser and existing-browser sections, mounted by
  // BrowserPanel. Mapped with it so a control either one gains stays indexed.
  'ComputerUsePanel.tsx': 'computer-use',
  // The setup card ComputerUsePanel mounts. Its Private desktop switch is drawn only on
  // a Linux gateway with no desktop session; a search for it opens the Computer Use tab.
  'ComputerUseSetupStatus.tsx': 'computer-use',
  'InstancesPanel.tsx': 'instances',
  'WebhooksPanel.tsx': 'webhooks',
  'SecurityPanel.tsx': 'security',
  // SecurityPanel.tsx's section owners, mapped with it to the Security tab.
  'SecurityPanelPosture.tsx': 'security',
  'SecurityPanelApprovals.tsx': 'security',
  'SecurityPanelDeniedCommands.tsx': 'security',
  'SecurityPanelDenyScope.tsx': 'security',
  'SecurityPanelSoftConfirm.tsx': 'security',
  'SecurityPanelTailnet.tsx': 'security',
  'SecurityPanelTrust.tsx': 'security',
  'SecurityPanelRedaction.tsx': 'security',
  'SecurityPanelSafetySwitches.tsx': 'security',
  'SecurityPanelBrowser.tsx': 'security',
  'SecurityPanelSshAgent.tsx': 'security',
  'SecurityPanelCoderToken.tsx': 'security',
  'SecurityPanelLayers.tsx': 'security',
  'SecurityPanelGovernance.tsx': 'security',
  'SecurityPanelBodyFields.tsx': 'security',
  // The review cards for settings files edited outside the dashboard, which
  // SecurityPanel.tsx mounts as its banner. No extractable primitive; mapped so
  // the hand-written `security.config-pending` entry stays anchored to its source.
  'SecurityPanelConfigPending.tsx': 'security',
  // Same for the card for missing Bots, in the same banner.
  'SecurityPanelBotsMissing.tsx': 'security',
  'OAuthAppPanel.tsx': 'connections',
  // The MCP sign-ins switch ConnectionsMcpPanel mounts under the Connections page.
  'McpSignInsSection.tsx': { tab: 'connections', params: { sub: 'connections' } },
  'SecretsPanel.tsx': 'secrets',
  'NotificationsPanel.tsx': 'notifications',
  'ShortcutsPanel.tsx': 'shortcuts',
  // Added upstream (auto-skill generation) without a mapping here, so its two
  // settings were absent from command-palette search. Registered while
  // converting this file for i18n.
  'SkillsPanel.tsx': 'skills',
  // Privacy owns the two data-collection switches. Mapped so a SettingRef to
  // `telemetry.enabled` resolves to a deep link into the control rather than a
  // CLI command the user has to paste.
  'PrivacyPanel.tsx': 'privacy',
  // Every per-channel panel (standalone or fan-out) carries a labelSuffix:
  // it disambiguates same-label rows across channels ("Folder name (Teams)")
  // AND makes the derived ids order-stable — occurrence-numbered ids
  // (`channels.folder-name-2`) silently re-target a different channel's row
  // whenever a panel is added earlier in file order.
  'SlackPanel.tsx': { tab: 'channels', params: { channel: 'slack' }, labelSuffix: 'Slack' },
  // The Slack Code cards SlackPanel mounts (the registered switches, code-channel defaults).
  'SlackCodePanel.tsx': { tab: 'channels', params: { channel: 'slack' }, labelSuffix: 'Slack' },
  // The code-channel defaults card SlackCodePanel lazy-loads behind its switch.
  'SlackCodeChannelDefaults.tsx': { tab: 'channels', params: { channel: 'slack' }, labelSuffix: 'Slack' },
  // The Share Slack access section SlackPanel mounts (slack.shared_access).
  'SlackSharedAccess.tsx': { tab: 'channels', params: { channel: 'slack' }, labelSuffix: 'Slack' },
  'WebexPanel.tsx': { tab: 'channels', params: { channel: 'webex' }, labelSuffix: 'Webex' },
  // Standalone per-channel panels, mounted by ChannelsPanel behind their
  // channel= key exactly like WebexPanel.
  'TeamsPanel.tsx': { tab: 'channels', params: { channel: 'teams' }, labelSuffix: 'Teams' },
  'WeixinPanel.tsx': { tab: 'channels', params: { channel: 'weixin' }, labelSuffix: 'WeChat' },
  'IMessagePanel.tsx': { tab: 'channels', params: { channel: 'imessage' }, labelSuffix: 'iMessage' },
  'WhatsAppPanel.tsx': { tab: 'channels', params: { channel: 'whatsapp' }, labelSuffix: 'WhatsApp' },
  // The shared bot-token panel: one source file whose labels render for the
  // channels that mount it, so each extracted primitive fans out into one
  // entry per channel. Webex is deliberately absent: ChannelsPanel routes
  // channel=webex to the standalone WebexPanel (mapped above), so a webex
  // fan-out entry would deep-link to controls that panel never renders.
  'BotChannelPanel.tsx': [
    { tab: 'channels', params: { channel: 'discord' }, labelSuffix: 'Discord' },
    { tab: 'channels', params: { channel: 'telegram' }, labelSuffix: 'Telegram' },
    { tab: 'channels', params: { channel: 'wecom' }, labelSuffix: 'WeCom' },
    { tab: 'channels', params: { channel: 'feishu' }, labelSuffix: 'Feishu' },
  ],
  // These channels' spec files render no primitive, but they carry the literal labels of
  // the credential fields BotChannelPanel draws, which settingsManual indexes.
  'DiscordPanel.tsx': { tab: 'channels', params: { channel: 'discord' }, labelSuffix: 'Discord' },
  'TelegramPanel.tsx': { tab: 'channels', params: { channel: 'telegram' }, labelSuffix: 'Telegram' },
  'WeComPanel.tsx': { tab: 'channels', params: { channel: 'wecom' }, labelSuffix: 'WeCom' },
  'FeishuPanel.tsx': { tab: 'channels', params: { channel: 'feishu' }, labelSuffix: 'Feishu' },
  'DeveloperPanel.tsx': 'developer',
  // Settings > Advanced: its rows are drawn from the gateway's config schema
  // (components/allSettings), so only the page's manual entry is indexed.
  'AdvancedPanel.tsx': 'advanced',
  // The Feature Previews cards DeveloperPanel mounts on its Feature Previews
  // page. Indexed on purpose: a control visible on a Settings pane that
  // search cannot find is the coverage gap settingsCoverage.test.ts exists to
  // close — and the hit reaches the labelled opt-in switch, not the page.
  'FeaturePreviewsSection.tsx': DEVELOPER_PREVIEWS,
  // The URL is offered only while its preview is enabled (settingsSearchCore).
  'SessionEnvironmentsCard.tsx': 'session-environments',
  // The Reply threads row FeaturePreviewsSection mounts in its Crew and bots
  // group (`dashboard.crewmate_threads`). Same tab, so a SettingRef to that
  // key deep-links to the row.
  'ReplyThreadsRow.tsx': DEVELOPER_PREVIEWS,

  // The per-harness switches under ACP runtime sharing, mounted inside that
  // preview's row while it is on. Their labels come from a table, so the
  // extractor skips them as dynamic; the parent preview row is the search hit.
  'ChatRuntimeSharingHarnessRows.tsx': DEVELOPER_PREVIEWS,
  // The default agent's opt-in MCP sets, mounted below the preview groups.
  'DefaultMcpGrantsSection.tsx': DEVELOPER_PREVIEWS,
  // The Session control row DeveloperPanel mounts after Agent MCP servers,
  // so a SettingRef to `agent.session_control` deep-links to it.
  'SessionControlSection.tsx': DEVELOPER_PREVIEWS,
  // The event and wake config switches DeveloperPanel mounts last on that page.
  'DevSwitchesSection.tsx': DEVELOPER_PREVIEWS,
  // The Decision models card, which FeaturePreviewsSection mounts. Its own file
  // because it is a list and a detail rather than one row, and mapped here for the
  // reason the section above is: a control on a Settings pane that search cannot
  // find is the coverage gap this map exists to close.
  //
  // Every entry it yields is GOVERNED, unlike the rest of this map: the fleet
  // ceiling `capabilities.decisions` can withdraw the whole card, so
  // `settingsSearchCore.DECISIONS_SETTING_IDS` withholds these ids from a search
  // that knows the feature is denied. A control added here without being added
  // there would advertise a row the page does not draw — `settingsSearchGovernance`
  // asserts the two stay in step.
  'DecisionsCard.tsx': DEVELOPER_PREVIEWS,
  // The card's per-point DETAIL panel, split into its own module so the card can
  // stay synchronous while this rides a lazy boundary. Mapped to the same tab: a
  // control added to it belongs to the same deep link, and leaving it unmapped
  // would mean the extractor never looks at the file at all.
  'DecisionsPointPanel.tsx': DEVELOPER_PREVIEWS,
  // The hosted provider's API key, drawn inside that provider's entry of the
  // decision model picker. Governed like the card it belongs to.
  'DecisionsHostedKeyField.tsx': DEVELOPER_PREVIEWS,
  'AboutPanel.tsx': 'about',
  // The Installed app updates group AboutPanel mounts below the gateway's own update rows.
  'AppUpdatesSection.tsx': 'about',
  // AboutPanel.tsx's owners (the in-app update step-up and request card; a gateway
  // install's Updates card body; the desktop app's Restart gateway row; the two
  // auto-update switches; the upcoming update notice). Mapped
  // with it so a control any of them gains stays indexed on the About tab.
  'AboutPanelUpdateFlow.tsx': 'about',
  'AboutPanelGatewayUpdate.tsx': 'about',
  'AboutPanelUpdateSwitches.tsx': 'about',
  'AboutPanelUpcomingUpdate.tsx': 'about',
  // The release notes section at the foot of About: its anchor backs the
  // manual about.release-notes entry.
  'ReleasesPanel.tsx': 'about',
  'DesktopGatewayRestartRow.tsx': 'about',
  'SttSettings.tsx': 'voice',
  'SttPointerHoldSettings.tsx': 'voice',
  // The `instances` tab mounts RemoteCrewPanel (SettingsPage.tsx), which also
  // renders InstancesPanel.tsx's AddInstanceForm — both files map to the same
  // tab so a primitive added to either lands on the right deep link.
  'RemoteCrewPanel.tsx': 'instances',
  // RemoteCrewPanel.tsx's component owners (one crew row, the Setting up row and
  // launch cards, the setup form's two cards, the page sections and the Add
  // Crew modal, the not-active-yet banner).
  'RemoteCrewPanelLaunch.tsx': 'instances',
  'RemoteCrewPanelCrewRow.tsx': 'instances',
  'RemoteCrewPanelSetupCards.tsx': 'instances',
  'RemoteCrewPanelCustomType.tsx': 'instances',
  'RemoteCrewPanelRemoveMemory.tsx': 'instances',
  'RemoteCrewPanelSections.tsx': 'instances',
  'RemoteCrewPanelResources.tsx': 'instances',
  'RemoteCrewPanelRestartBanner.tsx': 'instances',
  // Mounted below RemoteCrewPanel (SettingsPage.tsx); its on/off state is the
  // manual instances.remote-control entry.
  'RemoteControlCard.tsx': 'instances',
  // The phone card, which PhoneAccessSection mounts from components. Raw markup; mapped
  // so its hand-written search entry (`instances.phone-access`) stays anchored to its source.
  'TailnetMobileCard.tsx': 'instances',
  // Mounted from outside pages/settings, so each is also a root in panelRoots:
  // ImportPanel mounts PortabilityTab, FeaturePreviewsSection the gateway-wide
  // automatic-cards switch.
  'PortabilityTab.tsx': 'imports',
  'AutomaticCardSetting.tsx': DEVELOPER_PREVIEWS,
  // The KAS engine choice, which the Agent tab's KAS row mounts from
  // pages/developer beside OrchestratorMemoryToggle: its `agent.kas_bundle`
  // choice is an Agent-tab row.
  'KasBundleCard.tsx': 'agent',
  // The Kiro sign-in card, which the Kiro account tab mounts from pages/developer.
  // It has no extractable primitive; mapped so its hand-written search entry
  // (`kiro-account.kiro-sign-in` in settingsManual.ts) stays anchored to its source.
  'KiroSignInCard.tsx': 'kiro-account',
  // The Memory page Settings > Memory mounts from pages/overview. Its Pinned memory
  // switch is a bare Toggle, so it has no extractable primitive; mapped so its
  // hand-written search entry (`memory.pinned-memory`) stays anchored to its source.
  'MemoryTab.tsx': 'memory',
  // The weekly repeated-failures note switch, which MemoryFailuresCard mounts on the
  // Memory page's Failures tab; `focus` opens that tab.
  'RepeatedFailuresNoticeToggle.tsx': { tab: 'memory', params: { focus: 'failures' } },
  // The account sync switch, which MemoryTab mounts in the Memory Settings card on
  // the Memory page's Settings tab; `focus` opens that tab.
  'MemoryCloudSyncSetting.tsx': { tab: 'memory', params: { focus: 'settings' } },
  // The removed-lesson chat notice switch, on Global memory's Settings tab.
  'LessonSweepNoticeToggle.tsx': { tab: 'memory', params: { focus: 'settings' } },
  // Settings > Agent's Subagent Settings and Pre-started Sessions cards
  // (AgentRunSettings), which SettingsPage mounts from pages/overview. Their rows
  // are raw inputs and the file's own CfgNumber and CfgSelect, so they have no
  // extractable primitive; mapped so their hand-written search entries
  // (`agent.max-concurrent-subagents` and the rest in settingsManual.ts) stay
  // anchored to their source.
  'KiroCrewCfgTab.tsx': 'agent',
  'OrchestratorMemoryToggle.tsx': 'agent',
  // The Strands setup card, which the Agent tab's Strands row mounts from
  // pages/developer. Its Provider and Model labels read as generic words in a
  // search list, so the suffix names the harness.
  'StrandsSetupCard.tsx': { tab: 'agent', labelSuffix: 'Strands' },
  // The conductor remote-dispatch card FeaturePreviewsSection mounts: its
  // `work_ledger.remote_dispatch` switch is a Developer-tab row.
  'RemoteDispatchCard.tsx': DEVELOPER_PREVIEWS,
  // The edition rows FeaturePreviewsSection mounts. It only places
  // edition-registered components, so it has no extractable primitive.
  'EditionPreviewRows.tsx': DEVELOPER_PREVIEWS,
  // The per-app model rows ChatPanel's Model page mounts. Each row is labelled
  // with the app's own name, a dynamic label the extractor skips, so the file
  // yields no entry today; mapped so a static control added to it lands on the
  // Model page's deep link.
  'AppModelsSection.tsx': { tab: 'chat', params: { sub: 'models' } },
  // The link-pattern rule editor ChatPanel's Transcript page mounts. Its row is indexed
  // from the `<LinkPatternsEditor>` use in ChatPanel.tsx; mapped so a static control added
  // to the editor lands on the Transcript page's deep link.
  'ChatPanelLinkPatternsEditor.tsx': { tab: 'chat', params: { sub: 'transcript' } },
  // The favorite-session editor ChatPanel's Favorites page mounts. Its row is indexed
  // from the `<SessionFavoritesEditor>` use in ChatPanel.tsx.
  'ChatPanelSessionFavoritesEditor.tsx': { tab: 'chat', params: { sub: 'favorite-sessions' } },
  // The default-folder picker ChatPanel's Sessions page mounts.
  'DefaultSessionFolderSetting.tsx': { tab: 'chat', params: { sub: 'sessions' } },
  // The default approval mode picker ChatPanel's Sessions page mounts.
  'DefaultApprovalModeSetting.tsx': { tab: 'chat', params: { sub: 'sessions' } },
  // The per-creator session limit ChatPanel's Sessions page mounts.
  'SessionsPerCreatorSetting.tsx': { tab: 'chat', params: { sub: 'sessions' } },
  // The Optimize prompt instructions editor ChatPanel's Composer page mounts.
  'OptimizerInstructionsSetting.tsx': { tab: 'chat', params: { sub: 'composer' } },
  // The Title instructions editor ChatPanel's Sessions page mounts.
  'TitleInstructionsSetting.tsx': { tab: 'chat', params: { sub: 'sessions' } },
  // The all-bots Sessions list switch ChatPanel's Sessions page mounts.
  'ShowAllBotsSessionsRow.tsx': { tab: 'chat', params: { sub: 'sessions' } },
  // The Auto background row ChatPanel mounts in its Advanced > Turns card
  // (`agent.kas_auto_background`), so a SettingRef deep-links to it.
  'KasAutoBackgroundRow.tsx': { tab: 'chat', params: { sub: 'advanced' } },
  // The per-app session mutes NotificationsPanel's Sources page mounts. Each row
  // is labelled with the app's own name, a dynamic label the extractor skips;
  // mapped so a static control added to it lands on the Sources deep link.
  'AppSessionMuteSection.tsx': { tab: 'notifications', params: { sub: 'sources' } },
  // The "Let me choose how bots notify me" switch and the learned-rules list
  // NotificationsPanel's Sources page mounts.
  'NotificationsLearnedRules.tsx': { tab: 'notifications', params: { sub: 'sources' } },
  // The Web Push toggle NotificationsPanel's Desktop alerts page mounts.
  'NotificationsPushSection.tsx': { tab: 'notifications', params: { sub: 'alerts' } },
  // The Do not disturb select NotificationsPanel's Desktop alerts page mounts.
  'NotificationsDndRow.tsx': { tab: 'notifications', params: { sub: 'alerts' } },
  // The Smart notification switch at the top of NotificationsPanel's Sources page.
  'SmartNotificationSetting.tsx': { tab: 'notifications', params: { sub: 'sources' } },
  // The per-channel "Deliver to" route NotificationsPanel's Sources page mounts on
  // each runtime-fetched channel row; mapped so a static control added to it lands
  // on the Sources deep link.
  'NotificationsBridgeRoute.tsx': { tab: 'notifications', params: { sub: 'sources' } },
  // The Host battery level select NotificationsPanel's Sources page mounts on the
  // system.battery channel row; mapped so a static control added to it lands on the
  // Sources deep link.
  'NotificationsBatteryLevel.tsx': { tab: 'notifications', params: { sub: 'sources' } },
  // The Bot status mark choice, mounted by DisplayPanel's Appearance page.
  'CrewIndicatorSetting.tsx': { tab: 'display', params: { sub: 'appearance' } },
}

/** Panels whose controls sit in `case '<sub>':` pages of a SettingsSubNav;
 *  each entry gets `params.sub` from the case it is rendered under. */
const SUBNAV_CASE_PANELS = new Set(['ChatPanel.tsx', 'DisplayPanel.tsx', 'NotificationsPanel.tsx', 'DeveloperPanel.tsx'])

/** Map component name → our type enum. */
const PRIMITIVE_MAP: Record<string, SettingPrimitiveType> = {
  SettingsToggle: 'toggle',
  SettingsSelect: 'select',
  // A searchable dropdown is still a select to every consumer of this registry:
  // nothing branches on `SettingEntry.type`, so a distinct value would be surface
  // with no reader. Give it a distinct one only when something renders it apart.
  SettingsCombobox: 'select',
  SettingsMultiSelect: 'select',
  SettingsInput: 'input',
  SettingsStepper: 'stepper',
  SettingsButtonGroup: 'buttonGroup',
  // Shared composite controls that behave as settings rows and carry a `label`
  // prop: a credential field with reveal/replace/clear affordances, and a
  // string-list editor. Both render `data-setting-label` on their root, so
  // deep-link highlighting works exactly like the Settings* primitives. To
  // every consumer of this registry they are inputs (nothing branches on the
  // distinction), so they map onto 'input' rather than minting reader-less
  // type values.
  SecretField: 'input',
  TagListEditor: 'input',
  // Regex -> URL rule-pair editor (ChatPanel). Same composite contract: `label`
  // prop, `data-setting-label` on its frame, 'input' to every registry reader.
  LinkPatternsEditor: 'input',
  // Prompt-instructions editor: the same composite contract, a text box with
  // Save and Fill with default text.
  PromptInstructionsEditor: 'input',
  // Saved-favorites list editor (ChatPanel Sessions page). Same composite
  // contract: `label` prop, `data-setting-label` on its SettingsField frame.
  SessionFavoritesEditor: 'input',
}

const PRIMITIVES = Object.keys(PRIMITIVE_MAP)

/** The extractable tag names, exported (like PANEL_TAB_MAP) for the coverage
 *  gate: a hand-copied list there would silently miss a ninth primitive added
 *  here — the exact drift class the gate exists to catch. */
export const EXTRACTABLE_PRIMITIVE_TAGS: readonly string[] = PRIMITIVES

/** Convert a label to a kebab-case id segment. */
function toKebab(s: string): string {
  return s
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '')
}

/**
 * Extract a JSX prop's text, from a literal or a translation call.
 *
 * Literal forms:  `p="X"`, `p={'X'}`, `p={"X"}`
 * Translated:     `p={i18nT('key')}`, `p={t('key')}` (either helper)
 *
 * Both call names are accepted: converted files use the codemod's collision-free
 * `i18nT`, while code written by hand inside a component may use
 * `useTranslation()`'s `t`. Matching only one silently drops every setting using
 * the other — which is exactly how this regression happened (the extractor knew
 * `t(` while the codemod emitted `i18nT(`, and the registry generated 0 entries,
 * taking ALL of settings search down).
 *
 * A key absent from the catalog returns `undefined` (treated as dynamic and
 * skipped) rather than emitting the raw key as a searchable label — a search hit
 * reading `settings.display.language.label` would be worse than the setting
 * simply not being indexed.
 */
function extractStringProp(source: string, propName: string): string | undefined {
  const literalPatterns = [
    new RegExp(`${propName}="([^"]*)"`, 'g'),
    new RegExp(`${propName}=\\{'([^']*)'\\}`, 'g'),
    new RegExp(`${propName}=\\{"([^"]*)"\\}`, 'g'),
  ]
  for (const re of literalPatterns) {
    const m = re.exec(source)
    if (m) return m[1]
  }
  const tMatch = translationKeyMatch(source, propName)
  // `{{productName}}` is resolved to its stock default here, mirroring what
  // i18next's `defaultVariables` renders at runtime. The registry is a SEARCH
  // corpus: leaving the raw placeholder in would make a user's query for the
  // product name stop matching these entries. The literal deliberately
  // duplicates DEFAULT_PRODUCT_NAME in `src/i18n/index.ts`: importing that
  // module here would drag i18next and every catalog into a build-time
  // script for one constant.
  if (tMatch) return withStockProductName(getEnCatalog()[tMatch])
  return undefined
}

/** Props whose conditional pair is read as its plain key. Not `description`: on-row
 *  copy that varies says something different per branch, so it stays skipped. */
const CONDITIONAL_PAIR_PROPS = new Set(['label', 'hint'])

/** A translation call's key, `p={i18nT('key')}` / `p={t("key")}` (either helper,
 *  optional inner whitespace), or the plain key of `p={flag ? i18nT('a') : i18nT('key')}`.
 *  A hint may also leave its condition's branch empty, `hint={flag ? undefined : i18nT('key')}`:
 *  the tip is hidden in that condition only, so the row is still indexed under its key. */
function translationKeyMatch(source: string, propName: string): string | undefined {
  const call = `(?:i18nT|t)\\(\\s*['"]([^'"]+)['"]\\s*\\)`
  const plain = new RegExp(`${propName}=\\{\\s*${call}\\s*\\}`).exec(source)?.[1]
  if (plain || !CONDITIONAL_PAIR_PROPS.has(propName)) return plain
  const variant = propName === 'hint' ? `(?:${call}|undefined)` : call
  return new RegExp(`${propName}=\\{\\s*[\\w.]+\\s*\\?\\s*${variant}\\s*:\\s*${call}\\s*\\}`).exec(source)?.[2]
}

/** A catalog string with `{{productName}}` resolved to its stock default, for the reason above. */
function withStockProductName(text: string | undefined): string | undefined {
  return text?.replaceAll('{{productName}}', 'Kiro Crew')
}

/** Return the catalog key when a JSX prop is a supported translation call. */
function extractTranslationKeyProp(source: string, propName: string): string | undefined {
  const key = translationKeyMatch(source, propName)
  if (!key) return undefined
  return getEnCatalog()[key] === undefined ? undefined : key
}

/**
 * Walk source from `start` (just after `<Component`) to find the complete
 * props string, respecting brace depth so `>` inside `{...}` (arrow fns,
 * ternaries) doesn't terminate the match early.
 *
 * Returns the props text (between the tag name and the closing `/>` or `>`),
 * or null if we can't find a valid close within a reasonable window.
 */
function extractJsxProps(source: string, start: number): string | 'ceiling' | 'unbalanced' | null {
  let depth = 0
  let inString: '"' | "'" | '`' | null = null
  const max = Math.min(source.length, start + 4000) // safety ceiling
  for (let i = start; i < max; i++) {
    const ch = source[i]
    // Handle string state: skip characters inside quoted strings
    if (inString !== null) {
      if (ch === '\\') {
        i++ // skip escaped character
        continue
      }
      if (ch === inString) {
        // Template literal: only exit if not an interpolation ${...}
        // (We don't need to track interpolation depth because we only care
        // about the template ending backtick at the top level of the string.)
        inString = null
      }
      continue
    }
    // A block comment (a JSX `{/* ... */}` note in a prop) is prose: an
    // apostrophe or brace in it opens nothing. Line comments are not skipped,
    // since `//` also appears in JSX text inside a prop (a URL).
    if (ch === '/' && source[i + 1] === '*') {
      const end = source.indexOf('*/', i + 2)
      i = end === -1 ? max : end + 1
      continue
    }
    // Not inside a string — check for string openers
    if (ch === '"' || ch === "'" || ch === '`') {
      inString = ch
      continue
    }
    if (ch === '{') {
      depth++
    } else if (ch === '}') {
      depth--
      if (depth < 0) return 'unbalanced'
    } else if (ch === '>' && depth === 0) {
      // Found the real closing `>` (or `/>` — the `/` is part of the preceding text)
      return source.slice(start, i)
    }
  }
  // Distinguish: hit the 4000-char ceiling vs hit EOF with unbalanced braces
  if (depth !== 0) return 'unbalanced'
  return 'ceiling'
}

/**
 * Extract settings entries from a single TSX source string.
 */
export function extractFromSource(
  source: string,
  fileName: string,
): { entries: SettingEntry[]; skipped: number } {
  const mapped = PANEL_TAB_MAP[path.basename(fileName)]
  if (!mapped) return { entries: [], skipped: 0 }
  const targets = Array.isArray(mapped) ? mapped : [mapped]

  const entries: SettingEntry[] = []
  let skipped = 0

  for (const primitiveName of PRIMITIVES) {
    // Match the opening tag and capture all props until the self-closing `/>`
    // or closing `>`. The naive `[^>]*` breaks when props contain `>` inside
    // JSX expression braces (e.g. `onChange={v => f(v)}`). Instead, we find
    // the tag start and then walk forward respecting brace depth to locate the
    // true end of the opening tag.
    const tagStartRe = new RegExp(`<${primitiveName}\\b`, 'g')
    let tagStartMatch: RegExpExecArray | null
    while ((tagStartMatch = tagStartRe.exec(source)) !== null) {
      const propsStart = tagStartMatch.index + tagStartMatch[0].length
      const props = extractJsxProps(source, propsStart)
      if (props === 'ceiling' || props === 'unbalanced') {
        const snippet = source.slice(propsStart, propsStart + 60).replace(/\n/g, ' ')
        console.warn(
          `[settingsExtract] SKIP (${props}) in ${fileName}: <${primitiveName} ${snippet}…`,
        )
        skipped++
        continue
      }
      const label = extractStringProp(props, 'label')
      if (!label) {
        skipped++
        continue
      }
      const labelKey = extractTranslationKeyProp(props, 'label')
      // A row's help may sit on the always-visible `description`, behind the
      // `hint` tip, or on both. The two are kept in separate fields so a reader
      // can tell on-row copy from tip prose: `description` holds only what the
      // row shows, `hint` only what its info tip shows. Readers that want all
      // of a row's help (search, the palette subtitle) join them through
      // `settingHelpText`.
      const description = extractStringProp(props, 'description')
      const hint = extractStringProp(props, 'hint')
      const configKey = extractStringProp(props, 'configKey')
      const settingId = extractStringProp(props, 'settingId')
      // A rail-hosting panel renders each page in a `case '<key>':` block;
      // search must open that page or the highlight finds nothing.
      const caseKey = SUBNAV_CASE_PANELS.has(path.basename(fileName))
        ? [...source.slice(0, tagStartMatch.index).matchAll(/\bcase '([a-z0-9-]+)':/g)].pop()?.[1]
        : undefined
      for (const target of targets) {
        const tab = typeof target === 'string' ? target : target.tab
        const targetParams = typeof target === 'string' ? undefined : target.params
        const params = caseKey ? { ...targetParams, sub: caseKey } : targetParams
        const suffix = typeof target === 'string' ? undefined : target.labelSuffix
        // Suffix only labelKey entries: highlighting resolves labelKey to the
        // rendered (un-suffixed) label, so DOM lookup still works. A literal
        // label IS the rendered text and must stay byte-identical. The raw
        // suffix rides along as `labelSuffix` so a localized display can
        // re-append it to the resolved (un-suffixed) catalog string.
        const displayLabel = suffix && labelKey ? `${label} (${suffix})` : label
        entries.push({
          id: '',
          label: displayLabel,
          ...(labelKey ? { labelKey } : {}),
          ...(suffix && labelKey ? { labelSuffix: suffix } : {}),
          description: description || undefined,
          ...(hint ? { hint } : {}),
          tab,
          type: PRIMITIVE_MAP[primitiveName],
          occurrence: 1,
          ...(params ? { params } : {}),
          ...(configKey ? { configKey } : {}),
          ...(settingId ? { settingId } : {}),
        })
      }
    }
  }

  return { entries, skipped }
}

/** A directory of panel files, or one `file` in `dir` that a panel mounts. */
export interface ExtractRoot { dir: string; file?: string }

/** Every place panel source lives, given website/src. A settings panel that
 *  mounts a component from another pages/ directory adds it here, so the
 *  registry and the coverage gate both scan it. */
export function panelRoots(srcDir: string): ExtractRoot[] {
  return [
    { dir: path.join(srcDir, 'pages', 'settings') },
    { dir: path.join(srcDir, 'components'), file: 'TailnetMobileCard.tsx' },
    { dir: path.join(srcDir, 'pages', 'overview'), file: 'PortabilityTab.tsx' },
    { dir: path.join(srcDir, 'pages', 'overview'), file: 'MemoryTab.tsx' },
    { dir: path.join(srcDir, 'pages', 'overview'), file: 'RepeatedFailuresNoticeToggle.tsx' },
    { dir: path.join(srcDir, 'pages', 'overview'), file: 'MemoryCloudSyncSetting.tsx' },
    { dir: path.join(srcDir, 'pages', 'overview'), file: 'LessonSweepNoticeToggle.tsx' },
    { dir: path.join(srcDir, 'pages', 'overview'), file: 'KiroCrewCfgTab.tsx' },
    { dir: path.join(srcDir, 'pages', 'developer'), file: 'KasBundleCard.tsx' },
    { dir: path.join(srcDir, 'pages', 'developer'), file: 'KiroSignInCard.tsx' },
    { dir: path.join(srcDir, 'pages', 'developer'), file: 'OrchestratorMemoryToggle.tsx' },
    { dir: path.join(srcDir, 'pages', 'developer'), file: 'StrandsSetupCard.tsx' },
    // Not a root: DebugToolsTab.tsx, which DeveloperPanel mounts as Developer >
    // Debug tools. Its two switches are on-device debug instruments kept out of
    // search on purpose (see that file).
    { dir: path.join(srcDir, 'pages', 'chat', 'command-center'), file: 'AutomaticCardSetting.tsx' },
    // A Connections card's OAuth app part, opened in place on Settings → Connections.
    { dir: path.join(srcDir, 'pages', 'connections'), file: 'OAuthAppPanel.tsx' },
  ]
}

/** The panel files under `roots`, as full paths. A directory's files are
 *  sorted so dedup suffix assignment is deterministic cross-platform
 *  (readdirSync order is OS-dependent). */
export function rootFiles(roots: ExtractRoot[]): string[] {
  return roots.flatMap(({ dir, file }) =>
    (file ? [file] : fs.readdirSync(dir).filter(f => f.endsWith('.tsx')).sort()).map(f => path.join(dir, f)),
  )
}

/**
 * Extract settings from all panel files under the given roots.
 */
export function extractAll(roots: ExtractRoot[]): { entries: SettingEntry[]; skipped: number } {
  let allEntries: SettingEntry[] = []
  let totalSkipped = 0

  for (const file of rootFiles(roots)) {
    const source = fs.readFileSync(file, 'utf-8')
    const { entries, skipped } = extractFromSource(source, file)
    allEntries = allEntries.concat(entries)
    totalSkipped += skipped
  }

  // Assign ids with dedup and explicit occurrence field.
  // Occurrence order matches JSX source order within a panel (alphabetical file
  // iteration + top-to-bottom regex scan within each file).
  const idCounts = new Map<string, number>()
  for (const entry of allEntries) {
    const base = `${entry.tab}.${toKebab(entry.label)}`
    const count = (idCounts.get(base) ?? 0) + 1
    idCounts.set(base, count)
    const derived = count === 1 ? base : `${base}-${count}`
    entry.id = KEPT_SETTING_IDS.get(derived) ?? derived
    entry.occurrence = count
  }

  // Manual entries merge AFTER id assignment so an override can address a
  // generated entry by its final id, and hand-assigned ids never participate
  // in the dedup counters above.
  allEntries = mergeManualEntries(allEntries, SETTINGS_MANUAL)

  // Sort deterministically
  allEntries.sort((a, b) => a.tab.localeCompare(b.tab) || a.label.localeCompare(b.label))

  return { entries: allEntries, skipped: totalSkipped }
}

/**
 * Merge hand-curated entries (settingsManual.ts) into the generated list.
 *
 * A manual entry whose id equals a generated id REPLACES that entry — the
 * escape hatch for attaching deep-link params the file-level PANEL_TAB_MAP
 * cannot scope (e.g. SecurityPanel's `?section=` sub-selection). Any other
 * manual entry is appended. Callers sort afterwards, so order here is
 * irrelevant to the final registry.
 *
 * Validation throws at generation time rather than shipping a broken registry:
 * a duplicate manual id would silently shadow one of the two entries, and an
 * unresolvable labelKey would make deep-link highlighting query the DOM for a
 * label no locale ever renders.
 */
export function mergeManualEntries(generated: SettingEntry[], manual: ManualSettingEntry[]): SettingEntry[] {
  const seen = new Set<string>()
  const cat = getEnCatalog()
  const resolved: SettingEntry[] = []
  for (const m of manual) {
    if (seen.has(m.id)) {
      throw new Error(`settingsManual: duplicate manual entry id '${m.id}' — every manual entry needs a unique id`)
    }
    seen.add(m.id)
    if (cat[m.labelKey] === undefined) {
      throw new Error(
        `settingsManual: labelKey '${m.labelKey}' (entry '${m.id}') does not resolve in the English catalogs — use a key that exists in en.json/en.manual.json`,
      )
    }
    if (m.descriptionKey && cat[m.descriptionKey] === undefined) {
      throw new Error(
        `settingsManual: descriptionKey '${m.descriptionKey}' (entry '${m.id}') does not resolve in the English catalogs — use a key that exists in en.json/en.manual.json`,
      )
    }
    // Manual entries are key-only (the i18n gate forbids English prose
    // literals in hand-written source); materialize the English strings here
    // so the generated registry stays a plain-English search corpus.
    const { descriptionKey, ...rest } = m
    resolved.push({
      ...rest,
      label: withStockProductName(cat[m.labelKey]) as string,
      ...(descriptionKey ? { description: withStockProductName(cat[descriptionKey]) } : {}),
    })
  }
  const byId = new Map(resolved.map(m => [m.id, m]))
  const generatedIds = new Set(generated.map(g => g.id))
  const merged = generated.map(g => byId.get(g.id) ?? g)
  for (const m of resolved) {
    if (!generatedIds.has(m.id)) merged.push(m)
  }
  return merged
}

/** `?highlight=` value prefix that resolves a control by its schema config key
 *  instead of its English label — see `useSettingHighlight`. */
const HIGHLIGHT_KEY_PREFIX = 'key:'

/** Banner for the generated agent registry. JSON carries no comments, so the
 *  "do not edit" and the pointer to the scheme doc have to be a field. */
const AGENT_REGISTRY_COMMENT =
  'AUTO-GENERATED from the dashboard settings panels by '
  + 'website/scripts/gen-settings-registry.mjs — DO NOT EDIT. '
  + 'How to use a route: settings-deeplink.md (same directory).'

/**
 * One settings control as the AGENT sees it — enough to name a control and to
 * open it, and nothing more.
 *
 * `labelKey` / `labelSuffix` / `type` / `occurrence` / `params` are all
 * deliberately absent: they exist so the FRONTEND can re-resolve a label or
 * assemble a URL, and every one of them is a way for a reader that is not the
 * dashboard to build a subtly wrong link. The prebuilt `route` is what replaces
 * them.
 */
export interface AgentSettingEntry {
  /** Registry id, `<tab>.<kebab-label>` — the identity used in `?highlight=`. */
  id: string
  /** English label as the panel renders it. */
  label: string
  /** Settings tab key, for naming the destination in prose ("Display → …"). */
  tab: string
  /** Prebuilt in-app link `/settings/<tab>[/<sub>]?…&highlight=…`, usable verbatim. */
  route: string
  /** Help text the row shows on screen, when it has any. Safe to quote as on-row copy. */
  description?: string
  /** Help text behind the row's info tip, when it has any. Never shown on the row itself. */
  hint?: string
  /** Schema key this control writes, when it maps to exactly one. */
  configKey?: string
  /** What people call the setting: the dashboard search's own words, since the row's
   *  help is short. For finding the row, never copy to quote. */
  searchWords?: string
  /** Whether a guide link may open this setting (`src/guide/guideLinkRule.ts`). */
  guidable: boolean
}

/**
 * Project the UI registry onto the agent-facing subset, with a prebuilt route.
 *
 * The route is built by `settingsRoute`, the same adapter the command palette
 * uses, rather than assembled here from `tab` + `id`: a third of the entries
 * carry `params` whose second-level key must become a PATH SEGMENT, and a
 * reader that concatenated `/settings/<tab>?highlight=<id>` would land on a tab
 * with no pane selected and no control to flash. Shipping the finished link
 * means the agent never assembles one.
 *
 * `key:<configKey>` wins over the id form wherever a config key exists: the id
 * form resolves this registry's ENGLISH label against the rendered DOM, so it
 * cannot match a translated dashboard, while the `key:` form is a direct
 * `data-setting-key` lookup. Same rule `test_tips.py` enforces for the curated
 * tips' anchors.
 */
export function buildAgentRegistry(entries: SettingEntry[]): AgentSettingEntry[] {
  return entries.map(entry => ({
    id: entry.id,
    label: entry.label,
    tab: entry.tab,
    // The highlight source is the ONLY thing overridden — path segments and the
    // remaining query params stay `settingsRoute`'s business, so the two link
    // forms cannot drift on where a sub-selection lives.
    route: settingsRoute(
      entry.configKey ? { ...entry, id: `${HIGHLIGHT_KEY_PREFIX}${entry.configKey}` } : entry,
    ),
    ...(entry.description ? { description: entry.description } : {}),
    ...(entry.hint ? { hint: entry.hint } : {}),
    ...(entry.configKey ? { configKey: entry.configKey } : {}),
    ...(SETTINGS_KEYWORDS[entry.id]?.length ? { searchWords: SETTINGS_KEYWORDS[entry.id].join(', ') } : {}),
    // Whether a guide link may open it (`guideLinkRule.ts`, which the tab
    // runs on its own entries); the gateway pins this against its own rule.
    guidable: isLinkGuidableSetting(entry),
  }))
}

/**
 * Serialize the agent-facing registry bundled into the Python docs package
 * (`src/kiro_crew/docs/settings-registry.generated.json`).
 *
 * Emitted from the SAME extraction pass as `settingsRegistry.gen.ts` so the
 * agent's enumeration cannot describe a different set of controls than the
 * dashboard renders; the vitest guard byte-matches this output against the
 * committed file.
 */
export function generateAgentRegistryJson(entries: SettingEntry[]): string {
  const ids = new Set(entries.map(entry => entry.id))
  // An old id -> the id its row has now, for a link saved before a rename. The Slack
  // rows lost a tab of their own, then gained a suffix (`resolveLegacyHighlightId`).
  const slack = [...ids].flatMap(id => {
    const row = /^channels\.(.+)-slack$/.exec(id)?.[1]
    return row ? [[`slack.${row}`, id], [`channels.${row}`, id]] : []
  })
  const formerIds = Object.fromEntries([...slack, ...Object.entries(LEGACY_ID_EXACT)]
    .filter(([old, id]) => ids.has(id) && !ids.has(old)).sort())
  const payload = { $comment: AGENT_REGISTRY_COMMENT, settings: buildAgentRegistry(entries), formerIds }
  return `${JSON.stringify(payload, null, 2)}\n`
}

/**
 * Generate the TypeScript source for settingsRegistry.gen.ts.
 */
export function generateRegistrySource(entries: SettingEntry[]): string {
  const lines = [
    '// AUTO-GENERATED by scripts/gen-settings-registry.mjs — DO NOT EDIT',
    '// Re-generate with: npm run gen:settings',
    '',
    "import type { SettingEntry } from './settingsTypes'",
    '',
    'export const SETTINGS_REGISTRY: SettingEntry[] = ',
    JSON.stringify(entries, null, 2),
    '',
  ]
  return lines.join('\n')
}
