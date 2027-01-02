import { describe, it, expect } from 'vitest'
import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'

import { extractAll, extractFromSource, EXTRACTABLE_PRIMITIVE_TAGS, PANEL_TAB_MAP, panelRoots, rootFiles } from '../../scripts/settingsExtract'
import { SETTINGS_MANUAL } from '../components/commandPalette/settingsManual'

/**
 * Settings-search coverage gate.
 *
 * The registry behind Search Everywhere's Settings tab is EXTRACTED from panel
 * source (scripts/settingsExtract.ts), and the extractor is blind in three
 * specific ways. Each blindness once cost real coverage silently — a panel's
 * settings simply never appeared in search, and nothing anywhere went red:
 *
 *  1. A panel file absent from PANEL_TAB_MAP is skipped wholesale.
 *     (WhatsAppPanel shipped six primitives that were dropped this way.)
 *  2. A bare control (Toggle / Input / SimpleSelect / native input…) instead
 *     of a Settings* primitive is invisible to the extractor.
 *     (SecurityPanel grew to 2300+ lines with one extractable primitive.)
 *  3. A primitive whose label is a dynamic expression — not a string literal
 *     or a literal-key i18nT()/t() call — is silently counted as "skipped".
 *     (NotificationsPanel's per-category sound selects.)
 *
 * This gate turns all three silences into failures with an explicit,
 * per-instance accounting. Adding a control to a settings panel now requires
 * one of: using a Settings* primitive (auto-indexed), adding a
 * settingsManual.ts entry, or updating the accounting below with a reason a
 * reviewer can judge. Counts are pinned exactly (===): an unexplained increase
 * is a coverage regression, and a decrease means the accounting is stale.
 *
 * Residual path this gate does NOT close: a NEW shared composite control
 * defined under components/ (TagListEditor's own history) matches neither the
 * extractor's primitive list nor BARE_CONTROL_TAGS below, so its settings are
 * unindexed with no red until someone teaches the extractor the tag AND adds
 * it to BARE_CONTROL_TAGS. When introducing a shared labeled control, do both.
 */

const SRC_DIR = path.resolve(__dirname, '..')
const SETTINGS_DIR = path.join(SRC_DIR, 'pages', 'settings')

/** Panel basename -> full path, over every root the extractor scans. */
const PANEL_PATHS = new Map(
  rootFiles(panelRoots(SRC_DIR))
    .filter(f => !f.includes('.test.'))
    .map(f => [path.basename(f), f] as const),
)

/** Panel sources (tests excluded), sorted for stable failure output. */
function panelFiles(): string[] {
  return [...PANEL_PATHS.keys()].sort()
}

function readPanel(file: string): string {
  return fs.readFileSync(PANEL_PATHS.get(file) ?? path.join(SETTINGS_DIR, file), 'utf-8')
}

/* ────────────────────────────────────────────────────────────────────────── */
/* 1. PANEL_TAB_MAP completeness                                              */
/* ────────────────────────────────────────────────────────────────────────── */

/**
 * Panel files deliberately NOT in PANEL_TAB_MAP, each with the reason a
 * reviewer needs. A new panel file must land either in the map or here —
 * an unlisted file fails, so the choice is always conscious.
 */
const UNMAPPED_PANELS: Record<string, string> = {
  'SecurityPanelApprovalModes.tsx': "the top of the Security tab's How approvals work: the full text of each approval mode, read-only, no setting",
  'SecurityPanelApprovalFlow.tsx': "the Security tab's How approvals work explainer: eight fixed example cases stepped through a drawing; it reads none of the user's rules and holds no setting",
  'MemoryPanel.tsx': 'Settings > Memory, the memory page for Global memory and each bot: records, profile docs and backups, no config setting',
  'remoteCrewTunnelError.tsx': "a Remote Crew row's connect-failure text (one sentence, the raw error folded under it); zero controls, no setting",
  'BrowserEngineSection.tsx': "the Browser tab's Engine row under More (Harness and Chromium versions) with a Redownload action; status and one action, no setting of its own",
  'BrowserStatusCard.tsx': "the Browser tab's main card (browser, status dot, one state-dependent Install / Retry / Allow / Connect / Disconnect action); it reports the engine and holds no setting",
  'ComputerUseSetupDialog.tsx': "the Computer Use setup dialog that walks the install and macOS permission steps; it runs setup actions and holds no setting",
  'KiroHarnessFallbackNote.tsx': 'informational note ChatPanel mounts above the fallback pickers on a Kiro harness, zero controls',
  'RotateByNote.tsx': "the Secrets tab's read-only rotate-by line and Rotation due chip under a vault entry, zero controls",
  'ChannelDisabledPanel.tsx': 'informational placeholder (locked/loading/error states), zero controls',
  'ChannelFolderBackfill.tsx': 'one action button shared by the channel panels; files existing conversations into the folder the OWNING panel configures, and holds no setting of its own',
  'CustomSoundsSection.tsx': 'the Notifications tab\'s add-a-sound form (name + tones) and the list of saved sounds; it creates entries rather than holding settings, and the sounds it saves are chosen through the per-category pickers NotificationsPanel already indexes',
  'CustomThemeRow.tsx': "one row of the Display tab's Appearance > Custom & Installed Themes list: a theme's name and its Edit, Refresh and Delete actions; it acts on one theme and holds no setting",
  'FeatureTipsList.tsx': "the Chat tab's Discovery list of every curated tip, each with its own action button that navigates to the tip's setting; it reads the tip pool and holds no setting",
  'FollowDefaultModelAction.tsx': 'one action button under the Chat tab\'s Default Model that counts, then clears, the model older chats keep; it holds no setting of its own',
  'ChannelsPanel.tsx': 'list-detail shell routing to per-channel panels; carries no controls of its own',
  'CrewVersionStatus.tsx': "a connected Remote Crew row's version badge and its Update action; it reports and acts on one crew, and holds no setting",
  'DecisionsProviderPicker.tsx': 'the Decisions card\'s provider choice writes a preset id, or a SageMaker endpoint\'s name, region and profile, through the owner-only PUT /api/decisions/provider, not a config path, so there is no configKey to index; it is reached through the card the developer.decisions entry deep-links to',
  'InstanceFormFields.tsx': 'per-instance CRUD form fields (add/edit crew), not global settings',
  'McpManagement.tsx': 'rendered on the MCP Servers page (`/mcp`), not on a Settings tab — a settings deep link would be dead; its per-server switches are table rows keyed by server, not Settings* primitives',
  'McpManagementAssessment.tsx': "McpManagement.tsx's read-only Sharing assessment view, rendered on the MCP Servers page (`/mcp`), zero settings",
  'McpManagementLaunchReview.tsx': "McpManagement.tsx's launch review and refused-row panels, per-server approvals rather than settings, rendered on the MCP Servers page (`/mcp`)",
  'McpManagementCwdQuestion.tsx': "McpManagement.tsx's working-folder question dialog, a per-server answer asked before sharing, rendered on the MCP Servers page (`/mcp`), zero settings",
  'McpManagementHero.tsx': "McpManagement.tsx's hero, reload banner and approval card, rendered on the MCP Servers page (`/mcp`), zero settings",
  'McpShareDiagram.tsx': "the MCP sharing hero's non-interactive Off/On picture of what sharing does, rendered on the MCP Servers page (`/mcp`); no controls",
  'MobileConnectMethodsReadError.tsx': "the Security tab's notice that the phone-connect methods could not be read, with a Try again that reads them again; no setting and no control writes a config path",
  'PhoneAccessSection.tsx': "the Remote Crew tab's phone access card: a wrapper that mounts TailnetMobileCard's guided pairing steps; no Settings* primitive and no control writes a config path",
  'OptionalSdkCard.tsx': 'read-only install-command card the Feishu, Teams and WhatsApp panels mount when their optional SDK is missing; a copy button and, for Feishu on the desktop app, a one-shot Install action, no setting and no control writes a config path',
  'PeoplePanel.tsx': 'read-only list of who has used this Crew and where access is managed; no setting and no control writes a config path',
  'PeopleCrew.tsx': 'the one People list with source chips and the name-and-picture dialog; display-only edits and one-shot actions with their own routes, no setting and no control writes a config path',
  'PeopleModes.tsx': 'the pieces PeoplePanel mounts beside the sources (invalid state, a source status badge, the Console link); no setting and no control writes a config path',
  'PeopleSources.tsx': 'the People connection-source cards: status, people counts, the owner\'s invite buttons and the Crew link to copy; no setting and no control writes a config path',
  'PeopleAdvanced.tsx': 'the owner-only Advanced section of the People tab, which shows only under the Shared Crew preview; its controls write dashboard.shared_crew.* paths, but a search hit would deep-link to a tab that is hidden unless the preview is on, so they stay out of settings search',
  'SecretUsage.tsx': "the Secrets item pane's read-only Used by card and the delete confirmation's in-use line; it lists where an item is used and holds no setting",
  'secretsOwnerOnly.tsx': "the hook and the one notice the Secrets panel shows in place of the vault when it is held (a teammate, or a relay caller); one StatusNotice, no setting and no control writes a config path",
  'SharedAccessSetup.tsx': 'the dashed People card for a connection source not set up yet; guidance and links to existing guides, no setting and no control writes a config path',
  'SsmInvite.tsx': 'the SSM tab of the People invite dialog and its row in the People list: a one-time link form with its own create and remove routes; no setting and no control writes a config path',
  'TailscaleInvites.tsx': 'the People invite dialog: a one-time invite form and the Tailscale credential connect field, both actions with their own Connect and Disconnect routes; no setting and no control writes a config path',
  'PostureDisclosure.tsx': "read-only disclosure rows for SecurityPanel's posture section (manual entry security.live-security-posture)",
  'PromptInstructionsEditor.tsx': "the shared prompt-instructions composite; each page that mounts it is mapped and its row is indexed from that `<PromptInstructionsEditor>` use (chat.optimize-prompt-instructions, chat.title-instructions), so the editor has no tab of its own",
  'AboutPanelUpdateChanges.tsx': "read-only list of the changes an available update brings, under About > Updates; zero controls",
  'useLaunchMemorySource.tsx': 'one-time snapshot selection for a new Crew, not a saved setting',
  'RemoteCrewWindowsNotice.tsx': "the Remote Crew Set-up tab's Windows-gateway notice in place of the AWS checklist; text and a guide link, zero controls",
  'ReportProblemCard.tsx': 'feedback action card, no settings',
  'SettingsSearch.tsx': 'the settings search box itself — indexing it would be self-referential',
  'SlackSetupWizard.tsx': "the Slack setup wizard: one-time steps that write the same slack.* fields the Slack panel's own form (indexed) holds, so it adds no searchable setting",
  'SlackWizardDiagram.tsx': "the setup wizard's non-interactive pictures of where to click in Slack; no controls",
  'SlackUnsavedMark.tsx': 'the two status marks the Slack panel draws at a control ("Not saved yet" at an edited field, "Saved." at a flipped switch); text only, no setting',
  'SlackManifestUpdate.tsx': "the Slack Code section's update-your-Slack-app panel (install status, copy manifest, App Manifest link, Check again); it reports and acts on the installed app and holds no setting",
  'SlackOwnerClaim.tsx': "the Slack Identity & access card's Claim in Slack block (open window, candidates, This is me, Clear owner); it acts on the owner the Owner Slack member ID setting beside it already indexes, and holds no setting of its own",
  'SttRetentionNote.tsx': "read-only line under SttSettings' provider picker on where the audio goes; a docs link, zero controls",
  'ThemeDroppedRulesNotice.tsx': 'informational notice, zero controls',
  'WatchesSection.tsx': "the Webhooks tab's list of watches, each a record with its own switch, Test and Delete; no control writes a config path",
  'NewWatchDialog.tsx': 'the New watch form the Webhooks tab opens; it creates one watch record and holds no setting',
  'WatchTestOutcome.tsx': 'what a test check of one watch found; read-only text, zero controls',
  'TranslucentPanelsPreview.tsx': 'aria-hidden illustration under the Translucent panels switch (registry id display.translucent-panels, on DisplayPanel); it holds no control of its own',
}

describe('settings coverage gate — PANEL_TAB_MAP completeness', () => {
  it('every panel file is either mapped or explicitly waived', () => {
    const unaccounted = panelFiles().filter(
      f => !(f in PANEL_TAB_MAP) && !(f in UNMAPPED_PANELS),
    )
    expect(
      unaccounted,
      'New settings panel file(s) with no PANEL_TAB_MAP entry. Map the file in ' +
      'scripts/settingsExtract.ts (so its Settings* primitives are indexed for ' +
      'search), or add it to UNMAPPED_PANELS here with the reason it holds no ' +
      'searchable settings.',
    ).toEqual([])
  })

  it('no waived (unmapped) panel renders extractable primitives', () => {
    // The WhatsAppPanel failure mode: primitives in an unmapped file are
    // dropped without any signal. A waived file that gains a primitive must
    // graduate into PANEL_TAB_MAP.
    const offenders: string[] = []
    for (const file of Object.keys(UNMAPPED_PANELS)) {
      if (!PANEL_PATHS.has(file)) continue
      const source = readPanel(file)
      for (const tag of EXTRACTABLE_PRIMITIVE_TAGS) {
        if (new RegExp(`<${tag}\\b`).test(source)) offenders.push(`${file}: <${tag}>`)
      }
    }
    expect(
      offenders,
      'A panel waived as "no searchable settings" now renders an extractable ' +
      'primitive, which PANEL_TAB_MAP silently drops. Move the file from ' +
      'UNMAPPED_PANELS into PANEL_TAB_MAP in scripts/settingsExtract.ts.',
    ).toEqual([])
  })

  it('map and waiver list stay consistent with the directory', () => {
    const files = new Set(panelFiles())
    // A mapped file that no longer exists silently indexes nothing.
    expect(
      Object.keys(PANEL_TAB_MAP).filter(f => !files.has(f)),
      'PANEL_TAB_MAP names a panel file that no longer exists.',
    ).toEqual([])
    expect(
      Object.keys(UNMAPPED_PANELS).filter(f => !files.has(f)),
      'UNMAPPED_PANELS names a panel file that no longer exists — prune it.',
    ).toEqual([])
    // A file in both lists means the waiver reason is stale.
    expect(
      Object.keys(UNMAPPED_PANELS).filter(f => f in PANEL_TAB_MAP),
      'A panel is both mapped and waived — remove it from UNMAPPED_PANELS.',
    ).toEqual([])
  })

  it('every component a panel mounts from another pages/ directory is scanned', () => {
    // An import like `../overview/PortabilityTab` puts that file's controls on
    // a Settings tab, but the extractor reads only its roots. One that renders
    // an extractable primitive must be a root, and so mapped.
    const missing: string[] = []
    for (const file of fs.readdirSync(SETTINGS_DIR).filter(f => f.endsWith('.tsx') && !f.includes('.test.'))) {
      for (const m of readPanel(file).matchAll(/^import [^'\n]+ from '(\.\.\/[\w/-]+)'/gm)) {
        const target = path.resolve(SETTINGS_DIR, `${m[1]}.tsx`)
        if (!fs.existsSync(target)) continue
        const source = fs.readFileSync(target, 'utf-8')
        if (!EXTRACTABLE_PRIMITIVE_TAGS.some(tag => new RegExp(`<${tag}\\b`).test(source))) continue
        const name = path.basename(target)
        if (PANEL_PATHS.get(name) !== target || !(name in PANEL_TAB_MAP)) missing.push(`${file} -> ${name}`)
      }
    }
    expect(
      missing,
      'A settings panel mounts a component from outside pages/settings that renders ' +
      'Settings* primitives, but the extractor never reads it. Add it to panelRoots ' +
      'and PANEL_TAB_MAP in scripts/settingsExtract.ts.',
    ).toEqual([])
  })

  it('a primitive in an extra root reaches the registry on its tab', () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'settings-root-'))
    try {
      fs.writeFileSync(
        path.join(dir, 'PortabilityTab.tsx'),
        '<SettingsToggle label="Restore on start" checked={on} onChange={setOn} />',
      )
      const { entries } = extractAll([{ dir, file: 'PortabilityTab.tsx' }])
      expect(entries.filter(e => e.label === 'Restore on start').map(e => e.tab)).toEqual(['imports'])
    } finally {
      fs.rmSync(dir, { recursive: true })
    }
  })
})

/* ────────────────────────────────────────────────────────────────────────── */
/* 2. Bare-control accounting                                                 */
/* ────────────────────────────────────────────────────────────────────────── */

/** Interactive control tags the extractor cannot see. `<Select` also matches
 *  the Radix compound select; native lowercase tags cover hand-rolled fields. */
const BARE_CONTROL_TAGS = [
  'Toggle', 'Switch', 'Checkbox', 'SimpleSelect', 'SearchableSelect',
  'SegmentedControl', 'Select', 'Input', 'Textarea', 'input', 'select', 'textarea',
] as const

type BareCounts = Partial<Record<(typeof BARE_CONTROL_TAGS)[number], number>>

/**
 * Exact per-file accounting of bare controls, with the coverage story for
 * each. "manual: <id>" means search reaches the control through that
 * settingsManual.ts entry; "transient" means it is not a persistent setting.
 */
const WAIVED_BARE_CONTROLS: Record<string, { counts: BareCounts; reason: string }> = {
  'DefaultApprovalModeSetting.tsx': {
    counts: { Toggle: 1 },
    reason: '"Apply to open chats" is an action, not a stored setting: it applies the default to open chats once and is off again after a reload, so search lands on the Default Approval Mode row it sits in (dashboard.default_approval_mode)',
  },
  'BrowserCredentialDomains.tsx': {
    counts: { Input: 1 },
    reason: "the chip editor's entry field for a new sign-in domain -- part of the browser.credentials.domains composite the extractor indexes whole (the list carries the configKey)",
  },
  'BrowserLocalOrigins.tsx': {
    counts: { Input: 1 },
    reason: "the chip editor's entry field for a new origin -- part of the dashboard.browser_local_origins composite the extractor indexes whole (the list carries the configKey)",
  },
  'AboutPanel.tsx': {
    counts: { SegmentedControl: 2 },
    reason: 'the two channel SegmentedControls share manual: about.update-channel',
  },
  'SessionEnvironmentsCard.tsx': {
    counts: { input: 1, Input: 1 },
    reason: 'transient: the provider radio only chooses which provider section is shown, and is not persisted; the Sprites API token is a vault credential field with Save/Remove semantics, never a config value',
  },
  'ChatPanelLinkPatternsEditor.tsx': {
    counts: { Input: 2 },
    reason: "LinkPatternsEditor's per-row pattern/url fields — part of a composite the extractor indexes whole (chat.text-link-patterns)",
  },
  'PromptInstructionsEditor.tsx': {
    counts: { textarea: 1 },
    reason: "PromptInstructionsEditor's text box — part of a composite the extractor indexes whole from each use (chat.optimize-prompt-instructions, chat.title-instructions)",
  },
  'ChatPanelSessionFavoritesEditor.tsx': {
    counts: { Input: 1, SearchableSelect: 2, SimpleSelect: 2 },
    reason: "SessionFavoritesEditor's draft form (label, agent, model, effort, memory mode) — part of a composite the extractor indexes whole (chat.favorite-sessions); nothing is written until the form's Save",
  },
  'DecisionsCard.tsx': {
    counts: { input: 1 },
    reason:
      'the sampling-share range input has no slider primitive, exactly as ' +
      "NotificationsPanel's volume does; it is reached through the card the " +
      'developer.decisions entry deep-links to, and a manual entry for it would ' +
      'advertise a row that the capabilities.decisions ceiling can withdraw',
  },
  'DecisionsProviderPicker.tsx': {
    counts: { input: 1, Input: 1 },
    reason:
      'the provider radio group and the SageMaker endpoint fields: not a config path ' +
      '(the choice is written through the owner-only provider route as a preset id, ' +
      'or as an endpoint name, region and profile the gateway checks), and they sit ' +
      'inside the card the developer.decisions entry deep-links to',
  },
  'DisplayPanel.tsx': {
    counts: { SimpleSelect: 1, Input: 1, input: 1 },
    reason: 'theme-install form (source picker + location, plus the hidden zip file picker behind the upload source) — transient install flow, not settings',
  },
  'InstanceFormFields.tsx': {
    counts: { SimpleSelect: 1, input: 9 },
    reason: 'per-instance add/edit CRUD form fields, not global settings',
  },
  'CustomSoundsSection.tsx': {
    counts: { Input: 4 },
    reason: 'add-a-custom-sound forms (tone card: name + per-tone number fields; audio-file card: name + file picker) — they create entries, not persistent settings',
  },
  'NotificationsBatteryLevel.tsx': {
    counts: { Select: 1 },
    reason:
      'the Host battery level Select renders on the runtime-fetched system.battery ' +
      'channel row and writes power.low_battery_pct (manual: notifications.sources)',
  },
  'NotificationsBridgeRoute.tsx': {
    counts: { Select: 1, input: 1 },
    reason:
      'the per-channel "Deliver to" chat-app checkboxes and the priority-floor Select ' +
      'render on runtime-fetched channel rows, offering only the chat apps connected ' +
      'right now (manual: notifications.sources)',
  },
  'NotificationsPanel.tsx': {
    counts: { Toggle: 2, Select: 1, input: 1, SimpleSelect: 1 },
    reason:
      'per-channel mute Toggle + priority Select render runtime-fetched rows ' +
      '(manual: notifications.sources); the volume range input has no slider ' +
      'primitive (manual: notifications.volume); the per-day sound-hours Toggle and ' +
      'its from/until SimpleSelect (one HourSelect) render once per weekday, reached ' +
      'through the sound-hours switch the extractor indexes ' +
      '(notifications.play-sounds-only-during-set-hours), which reveals them',
  },
  'PortabilityTab.tsx': {
    counts: { input: 7, SimpleSelect: 1 },
    reason: 'backup-restore form: the export\'s include-chat-history, include-agent-templates and memory-only boxes, the export zip file picker, the import\'s memory-only box, the import\'s replace-only box that also replaces the settings files, the import preview\'s per-template install box (one control rendered once per bundled template) and the merge/replace mode for that one import — per-export and per-import arguments, not persistent settings',
  },
  'MemoryTab.tsx': {
    counts: { Toggle: 1, SimpleSelect: 1, Input: 1, Textarea: 1, input: 2 },
    reason:
      'the Memory page: the Pinned memory Toggle (manual: memory.pinned-memory); the Lessons ' +
      'card\'s new-rule box and category picker and its per-row edit box, which edit lesson ' +
      'records, not settings; and the consolidation idle-hours and history-retention number ' +
      'fields, saved by the card\'s own Save button through PUT /api/memory/settings and not ' +
      'indexed for search yet',
  },
  'KiroCrewCfgTab.tsx': {
    counts: { Input: 1, SimpleSelect: 1, input: 3 },
    reason:
      'Settings > Agent\'s Subagent Settings and Pre-started Sessions cards: the ' +
      'max-concurrent field and the CfgNumber and CfgSelect rows (manual: ' +
      'agent.max-concurrent-subagents, agent.kept-ready, agent.uses-bot, agent.retire-after; the same ' +
      'two row components also draw Developer > Config\'s rows, which are not indexed for search yet); the ' +
      'auto-size ceiling field, drawn only while concurrency is 0 (auto) and not indexed for search ' +
      'yet; and the workspace row\'s directory edit box, which edits one workspace record, not a setting',
  },
  'RemoteCrewPanelSetupCards.tsx': {
    counts: { input: 8 },
    reason:
      'the Add Crew modal\'s setup-form AWS profile/region convenience fields (localStorage), ' +
      'which a deep link cannot open; plus the launch form\'s sign-in-on-launch checkbox, identity ' +
      'choice (2 radios), Identity Center start-URL/region and subnet ID fields — per-launch ' +
      'arguments sent with the launch request, not persistent settings',
  },
  'useLaunchMemorySource.tsx': { counts: { SimpleSelect: 1 }, reason: 'one-time source for this launch only' },
  'RemoteCrewPanelCustomType.tsx': {
    counts: { input: 2 },
    reason:
      'the launch form\'s custom instance type: the filter box over the runtime-fetched list ' +
      'and one radio rendered per offered type -- a per-launch argument sent with the launch ' +
      'request, not a persistent setting',
  },
  'RemoteCrewPanelRemoveMemory.tsx': {
    counts: { input: 1 },
    reason:
      'the keep-or-delete choice Remove, and Delete on a launched crew, ask about a crew\'s ' +
      'memory in the Kiro account: one radio rendered per option, an argument of that one ' +
      'Remove or Delete, not a persistent setting',
  },
  'RemoteCrewPanelCrewRow.tsx': {
    counts: { Toggle: 1 },
    reason:
      'the per-crew on/off switch rendered once per runtime-fetched crew row, a field of that ' +
      'crew\'s record, not a global setting',
  },
  'PeopleCrew.tsx': {
    counts: { Input: 1, input: 1 },
    reason:
      'the name-and-picture dialog (name, picture file) is a display-only edit saved by ' +
      'its own route: nothing here writes a config path, so there is no row for settings ' +
      'search to find',
  },
  'PeopleSources.tsx': {
    counts: { Input: 1 },
    reason:
      'the read-only Crew link field on the Tailscale source card is a copy target: nothing ' +
      'here writes a config path, so there is no row for settings search to find',
  },
  'PeopleAdvanced.tsx': {
    counts: { Toggle: 3, Input: 1 },
    reason:
      'the owner-only Advanced section of People: three switches and one number field rendered ' +
      'by a per-field helper (four rows), each writing a dashboard.shared_crew.* path; kept out of ' +
      'settings search because the People tab is hidden unless the Shared Crew preview is on',
  },
  'SecretsPanel.tsx': {
    counts: { Input: 7, textarea: 1 },
    reason:
      'add/edit form for one vault item (name, value, login fields, a website to add, note text, rotate-by date) ' +
      '— transient CRUD, not persistent knobs',
  },
  'SecurityPanelApprovals.tsx': {
    counts: { input: 1 },
    reason: "the YOLO confirmation's Don't show again checkbox -- a one-off acknowledgement of the confirmation, not a persistent setting; the card's duration radiogroup carries the data-setting-label anchor",
  },
  'SecurityPanelDeniedCommands.tsx': {
    counts: { Toggle: 3, Checkbox: 1, Input: 5 },
    reason:
      'per-rule + custom-rule Toggles are data-driven table rows ' +
      '(manual: security.denied-commands); the Checkbox is a confirm-modal ack; ' +
      'Inputs are the rule search filter, the add-custom-deny form, and the ' +
      'edit-custom-deny dialog\'s pattern + note fields (manual: security.your-custom-denies)',
  },
  'SecurityPanelDenyScope.tsx': {
    counts: { Checkbox: 1 },
    reason: "a confirm-modal ack (setting a deny rule's stop to Off); the stop itself is a per-rule table row (manual: security.denied-commands)",
  },
  'SecurityPanelSoftConfirm.tsx': {
    counts: { Toggle: 1, Input: 1 },
    reason:
      'one switch per catalog row, a data-driven list (the section title is the indexed anchor), ' +
      'and the Input is the row filter',
  },
  'SecurityPanelTailnet.tsx': {
    counts: { Toggle: 1 },
    reason: 'the tailnet-name trust switch (manual: security.trust-this-machine-s-tailnet-name)',
  },
  'SecurityPanelTrust.tsx': {
    counts: { Checkbox: 1 },
    reason: 'a confirm-modal ack (blanket third-party app trust)',
  },
  'McpManagementHero.tsx': {
    counts: { input: 1 },
    reason:
      'the Review dialog\'s per-server "Always trust changes to this server" box: part of one ' +
      'approval press, stored with that server\'s launch approval, not a config path',
  },
  'SettingsSearch.tsx': {
    counts: { input: 1 },
    reason: 'the settings search box itself',
  },
  'SlackSetupWizard.tsx': {
    counts: { Input: 4 },
    reason:
      'transient: the setup wizard\'s alias, bot token, app-level token and member-ID entries; ' +
      'each is a one-time step whose stored field the Slack panel form below indexes',
  },
  'SlackCodeChannelDefaults.tsx': {
    counts: { SimpleSelect: 4 },
    reason:
      'the code-channel default folder, agent, effort and approval-mode pickers: one nested ' +
      'slack.code_channel_defaults object, reached through the Code channels switch the ' +
      'extractor indexes (channels.code-channels-slack), which reveals them',
  },
  'SlackPanel.tsx': {
    counts: { Input: 1 },
    reason: "TagListEditor's internal draft input — part of a composite the extractor indexes whole",
  },
  'SlackSharedAccess.tsx': {
    counts: { Input: 2 },
    reason:
      'the member-ID draft input of the People with access list: an input to the Add ' +
      'action, whose list (slack.shared_access.user_ids) is indexed through the section; ' +
      'and the name field rendered once per listed person, a field of that person\'s ' +
      'record saved by its own route, not a config path',
  },
  'SsmInvite.tsx': {
    counts: { Input: 1 },
    reason:
      'the alias field of the SSM invite form, an input to a one-shot action, not a ' +
      'persistent setting: nothing here writes a config path, so there is no row for ' +
      'settings search to find',
  },
  'TailscaleInvites.tsx': {
    counts: { Toggle: 1, Input: 2, input: 1, textarea: 1 },
    reason:
      'the invite form (emails, reusable, alias, picture) and the Tailscale API key ' +
      'field are inputs to one-shot actions, not persistent settings: nothing here ' +
      'writes a config path, so there is no row for settings search to find',
  },
  'WebhooksPanel.tsx': {
    counts: { Toggle: 1 },
    reason:
      'the per-connection on/off switch rendered once per saved connection, a field of that ' +
      'connection\'s record, not a global setting',
  },
  'WatchesSection.tsx': {
    counts: { Toggle: 1 },
    reason:
      'the per-watch on/off switch rendered once per saved watch, a field of that ' +
      'watch\'s record, not a global setting',
  },
  'NewWatchDialog.tsx': {
    counts: { Checkbox: 1, Input: 2, SearchableSelect: 5, SegmentedControl: 1, Textarea: 2 },
    reason: 'the New watch form: it creates one watch record, so its fields are not persistent settings',
  },
  'WhatsAppPanel.tsx': {
    counts: { SimpleSelect: 1 },
    reason: 'add-a-group action picker (value always empty) — an action menu, not a setting',
  },
}

function countBareControls(source: string): BareCounts {
  const counts: BareCounts = {}
  for (const tag of BARE_CONTROL_TAGS) {
    const matches = source.match(new RegExp(`<${tag}\\b`, 'g'))
    if (matches) counts[tag] = matches.length
  }
  return counts
}

describe('settings coverage gate — bare controls', () => {
  it('bare interactive controls in panel files match the accounting exactly', () => {
    const problems: string[] = []
    for (const file of panelFiles()) {
      const actual = countBareControls(readPanel(file))
      const expected = WAIVED_BARE_CONTROLS[file]?.counts ?? {}
      const tags = new Set([...Object.keys(actual), ...Object.keys(expected)]) as Set<
        (typeof BARE_CONTROL_TAGS)[number]
      >
      for (const tag of tags) {
        const a = actual[tag] ?? 0
        const e = expected[tag] ?? 0
        if (a !== e) problems.push(`${file}: <${tag}> ×${a} (accounted ×${e})`)
      }
    }
    expect(
      problems,
      'Bare-control count drifted from WAIVED_BARE_CONTROLS. A bare control is ' +
      'invisible to settings search — for a persistent setting use a Settings* ' +
      'primitive from components/settings.tsx (auto-indexed), or add a ' +
      'settingsManual.ts entry plus a data-setting-label anchor; then update the ' +
      'accounting here with a reason. A count DECREASE means stale accounting — ' +
      'shrink the waiver so it cannot mask a later regression.',
    ).toEqual([])
  })
})

/* ────────────────────────────────────────────────────────────────────────── */
/* 3. Dynamic-label skip accounting                                           */
/* ────────────────────────────────────────────────────────────────────────── */

/**
 * Primitives whose label the extractor cannot resolve, per file, with where
 * the coverage lives instead. gen-settings prints these as "N dynamic labels
 * skipped"; this pins each one so a new silent skip fails the build.
 */
const EXPECTED_DYNAMIC_SKIPS: Record<string, { count: number; reason: string }> = {
  'ChatRuntimeSharingHarnessRows.tsx': {
    count: 1,
    reason:
      'one switch per harness that may share a chat runtime, labelled from the ' +
      'CHAT_SHARING_HARNESSES table so each later harness is one row; the switches show ' +
      'only inside the ACP runtime sharing preview row while it is on, and that indexed ' +
      'row is the search hit that reaches them',
  },
  'BrowserLiveSection.tsx': {
    count: 1,
    reason:
      "the sign-in switch is labelled with the edition provider's name, which only the " +
      'gateway knows, and the row exists only when an edition supplies a provider (the ' +
      'public build never renders it); it carries configKey browser.credentials.enabled, ' +
      'so a SettingRef or key link still lands on it',
  },
  'AppModelsSection.tsx': {
    count: 1,
    reason:
      'one model row per enabled app, labelled with that app\'s own display name; the ' +
      'set of apps is whatever is installed, so there is no fixed label to index. The ' +
      'rows sit on the Model page every chat.* model entry already deep-links to',
  },
  'AppSessionMuteSection.tsx': {
    count: 1,
    reason:
      'one mute switch per enabled app, labelled with that app\'s own display name; ' +
      'the set of apps is whatever is installed, so there is no fixed label to index. ' +
      'The rows sit on the Notifications Sources page beside each app\'s channels',
  },
  'OAuthAppPanel.tsx': {
    count: 4,
    reason:
      'one OAuth app part per Connections card: Client ID, Client secret (two shapes) and ' +
      'the Google entry\'s "Also save on …" switch. The card may be closed, so a generic ' +
      'entry would highlight a hidden field; settingsManual.ts indexes one OAuth app entry ' +
      'per provider (and one for Google), and that highlight opens the card first',
  },
  'SessionEnvironmentsCard.tsx': {
    count: 6,
    reason: 'Coder, Sprites and boxd per-profile CRUD fields, the Coder per-profile template field (picker or free text) and the per-profile stop switch depend on configured rows and cannot be global deep links; the Session Environments page owns them behind its provider choice',
  },
  'BotChannelPanel.tsx': {
    count: 17,
    reason:
      'labels arrive through BotChannelSpec props (per-channel copy decided by the ' +
      'mounting wrapper); the static-label primitives in the same file fan out per channel',
  },
  'DecisionsPointPanel.tsx': {
    count: 3,
    reason:
      "the per-point scope switch, the sub-agent task switch on model.route's panel and " +
      "model.route's tier pickers take their label from the card's Record keyed by the " +
      'SERVER id (the scope name, the tier), which is what lets a gateway ship another ' +
      'point or scope with no edit here — the same arrangement AgentBackendTab uses for ' +
      'capability labels. All are one level ' +
      'inside the card the developer.decisions entry deep-links to, and a manual ' +
      'entry would advertise a row the capabilities.decisions ceiling can withdraw',
  },
  'NotificationsPanel.tsx': {
    count: 1,
    reason:
      'per-category sound SettingsSelect renders label={i18nT(CATEGORY_LABEL_KEY[cat])} ' +
      'inside a map over a closed union — indexed via manual entries ' +
      'notifications.sound-category-*',
  },
  'SecretsPanel.tsx': {
    count: 1,
    reason:
      'the managed pane labels its SecretField with the slot copy (managedLabel), the anchor ' +
      'the settingsManual secrets.* entries highlight; one pane per transient credential slot',
  },
}

describe('settings coverage gate — dynamic-label skips', () => {
  it('every dynamic label the extractor skips is accounted for', () => {
    const problems: string[] = []
    for (const file of panelFiles()) {
      if (!(file in PANEL_TAB_MAP)) continue
      const { skipped } = extractFromSource(readPanel(file), file)
      const expected = EXPECTED_DYNAMIC_SKIPS[file]?.count ?? 0
      if (skipped !== expected) problems.push(`${file}: skipped ${skipped} (accounted ${expected})`)
    }
    expect(
      problems,
      'A Settings* primitive with a dynamic label is silently dropped from search. ' +
      'Make the label a literal i18nT(\'key\') on the primitive itself, or add a ' +
      'settingsManual.ts entry for it and record the skip in EXPECTED_DYNAMIC_SKIPS ' +
      'with a reason.',
    ).toEqual([])
  })

  it('skip accounting names only mapped, existing files', () => {
    const files = new Set(panelFiles())
    expect(
      Object.keys(EXPECTED_DYNAMIC_SKIPS).filter(f => !files.has(f) || !(f in PANEL_TAB_MAP)),
      'EXPECTED_DYNAMIC_SKIPS entry for a file that is missing or unmapped — prune it.',
    ).toEqual([])
  })
})

/* ────────────────────────────────────────────────────────────────────────── */
/* 4. Manual entries stay anchored to real panel source                       */
/* ────────────────────────────────────────────────────────────────────────── */

describe('settings coverage gate — manual entries anchor to panel source', () => {
  it("every manual entry's labelKey appears in a panel file mapped to its tab", () => {
    // A settingsManual entry deep-links by resolving its labelKey and querying
    // the DOM for a matching data-setting-label anchor. Nothing else ties the
    // entry to the panel, so a refactor that renames or drops the key silently
    // kills both the highlight and (eventually) the row itself while the
    // registry keeps offering the ghost entry. Requiring the key to appear in
    // the tab's panel source (as an anchor attribute or a rendered label)
    // fails the build the moment they drift apart.
    const filesByTab = new Map<string, string[]>()
    for (const [file, target] of Object.entries(PANEL_TAB_MAP)) {
      const targets = Array.isArray(target) ? target : [target]
      for (const t of targets) {
        const tab = typeof t === 'string' ? t : t.tab
        filesByTab.set(tab, [...(filesByTab.get(tab) ?? []), file])
      }
    }
    const sourceCache = new Map<string, string>()
    const src = (f: string) => {
      if (!sourceCache.has(f)) sourceCache.set(f, readPanel(f))
      return sourceCache.get(f)!
    }
    const orphans: string[] = []
    for (const entry of SETTINGS_MANUAL) {
      const candidates = filesByTab.get(entry.tab) ?? []
      if (!candidates.some(f => src(f).includes(entry.labelKey))) {
        orphans.push(`${entry.id}: labelKey '${entry.labelKey}' not found in any ${entry.tab}-tab panel`)
      }
    }
    expect(
      orphans,
      "A settingsManual entry's labelKey no longer appears in its tab's panel " +
      'source — the deep-link anchor is gone or renamed. Restore the ' +
      'data-setting-label anchor (or update/remove the manual entry).',
    ).toEqual([])
  })
})

/* ────────────────────────────────────────────────────────────────────────── */
/* Rail pages: a search hit must name a page the Chat rail actually has      */
/* ────────────────────────────────────────────────────────────────────────── */

describe('settings coverage gate — Chat rail pages', () => {
  it('every Chat control is tagged with a page the rail lists', () => {
    // Settings ▸ Chat is a facade over sibling owners: read them as one text, owners first,
    // so a control an owner gained has no `case` above it and reads as off the rail.
    const source = [
      'ChatPanelLinkPatternsEditor.tsx', 'chatPanelOptions.ts', 'useChatPanelDashboard.ts',
      'useChatPanelModels.ts', 'useChatPanelTypedFields.ts', 'ChatPanel.tsx',
    ].map(readPanel).join('\n')
    const railStart = source.indexOf('= [', source.indexOf('const railItems'))
    const railBlock = source.slice(railStart, source.indexOf('\n  ]', railStart))
    const railKeys = [...railBlock.matchAll(/key: '([a-z0-9-]+)'/g)].map(m => m[1])
    expect(railKeys.length).toBeGreaterThan(1)

    const { entries } = extractFromSource(source, 'ChatPanel.tsx')
    expect(entries.length).toBeGreaterThan(0)
    const offRail = entries
      .filter(e => !railKeys.includes(String(e.params?.sub)))
      .map(e => `${e.label ?? e.labelKey} -> ${String(e.params?.sub)}`)
    expect(offRail, 'search would open a page the rail does not have').toEqual([])
  })

  it('tags each control with the page whose case renders it', () => {
    const { entries } = extractFromSource(
      `switch (active) {
        case 'composer':
          return <SettingsToggle label="Quick Send" checked={x} onChange={f} />
        case 'advanced':
          return <SettingsToggle label="Prevent sleep" checked={x} onChange={f} />
      }`,
      'website/src/pages/settings/ChatPanel.tsx',
    )
    expect(entries.map(e => [e.label, e.params?.sub])).toEqual([
      ['Quick Send', 'composer'],
      ['Prevent sleep', 'advanced'],
    ])
  })

  it('leaves panels without a rail untouched', () => {
    const { entries } = extractFromSource(
      `case 'x': return <SettingsToggle label="Mode" checked={x} onChange={f} />`,
      'website/src/pages/settings/BrowserPanel.tsx',
    )
    expect(entries[0].params).toBeUndefined()
  })
})
