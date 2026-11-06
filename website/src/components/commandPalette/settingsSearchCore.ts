/**
 * settingsSearchCore — the ONE scorer for settings search.
 *
 * Both surfaces that search SETTINGS_REGISTRY call this module:
 *  - the Search Everywhere settings provider (`providers/settingsProvider.ts`)
 *  - the in-page Settings search box (`pages/settings/SettingsSearch.tsx`)
 *
 * It exists because the two grew separate copies of the corpus/rank logic and
 * immediately diverged (the localized-label corpus existed only in-page, so
 * the palette stayed English-only). A keyword or scoring fix must land once,
 * for both, or the same query ranks differently depending on where it is typed.
 *
 * Matching is PER PART and, for non-label parts, SUBSTRING-gated: a
 * subsequence that only exists by scattering letters across fields ("yolo"
 * spanning label+description+keywords), or through one long description ("so
 * You can fOLlow alOng"), is noise that buries real hits and trains users to
 * distrust the box. Labels keep full fuzzy matching — typo tolerance belongs
 * on the field the user is actually naming; a description or keyword counts
 * only when it literally contains the query. The deliberate trade: a query
 * spanning two fields ("voice speed" = tab + label) no longer matches — the
 * tab-prefix syntax (`voice: speed`) is the sanctioned cross-field query, and
 * the old joined corpus only ever matched one ordering of such queries anyway
 * (subsequences are order-dependent).
 *
 * Ranking tiers, best first:
 *  1. Label hit — the row IS the term (English label or localized label).
 *  2. Whole-word keyword hit — the query aligns with a word of a curated
 *     synonym ("yolo", "shutdown" in "until shutdown"). Ranks WITH labels
 *     (minus a 1-point tie edge, see keywordRankScore): synonyms are the
 *     advertised path to settings whose labels don't contain the term, so
 *     discounting them let scattered-subsequence label noise ("Your Role"
 *     for "yolo") outrank the intended target.
 *  3. Any other part hit, discounted ×0.6 — the row merely mentions the term
 *     in its description/keywords/tab.
 */
import { readDecisions } from '../../pages/settings/decisionsPreview'
import { isOverviewBuiltinSuppressed } from '../../pages/overviewBuiltins'
import { isRelayedPane } from '../../lib/basePath'
import { crewModeEnabled } from '../../lib/crewMode'
import { isStandaloneDisplay } from '../../lib/standaloneLastRoute'
import { isTouchFirst } from '../../lib/touchLayoutForm'
import { fuzzyMatch } from '../../utils/fuzzyMatch'
import { PREVIEW_CREW_CLIENT, PREVIEW_EXPLORE, PREVIEW_SESSION_ENVIRONMENTS, previewFlagsLocked, readPreviewFlag } from '../../utils/previewFlags'
import { i18nT } from '../../i18n/t'
import { isMac } from '../../utils/platform'
import { KIRO_SIGN_IN_SETTING_ID } from './kiroSignInSettingId'
import { FORMER_NAME_KEYS, SETTINGS_KEYWORDS } from './settingsKeywords'
import { settingsTabLabel } from './settingsTabLabel'
import { settingHelpText, type SettingEntry } from './settingsTypes'

export interface SettingEntryScore {
  /** Comparable score (same scale as fuzzyMatch). Higher is better. */
  score: number
  /** Match indices into `localizedLabel`, for highlight marks. Empty when the
   *  hit came from keywords, description, or the tab name. (In the English
   *  locale `localizedLabel` equals `entry.label`, so these highlight the
   *  English label there.) */
  indices: number[]
  /** Label as rendered in the active locale, fan-out suffix re-appended. */
  localizedLabel: string
  /** Which ranking tier produced `score` (see the module comment): the label,
   *  a whole-word synonym, or a description, synonym or tab name that contains
   *  the query (`score` already discounted). */
  tier: 'label' | 'synonym' | 'corpus'
  /** The synonym that produced the hit, when one did. */
  matchedKeyword?: string
}

/**
 * The entry's label in the active locale. Resolving `labelKey` drops the
 * fan-out suffix baked into `entry.label` ("Bot Token (Discord)" → "Bot
 * Token"), which would render per-channel entries as indistinguishable rows —
 * re-append it.
 */
/**
 * Registry id of the Decisions main toggle — the card's own switch.
 *
 * The card carries more rows than this one; :data:`DECISIONS_SETTING_IDS` below is
 * the whole governed set, and the predicate reads that.
 *
 * The registry is CODEGEN'd from the static settings tree, so it lists every entry
 * the build ships regardless of whether the running gateway offers it. This one is
 * governed: `capabilities.decisions` can withdraw the feature, and
 * the card then draws only the administrator's notice, with none of its controls. A search result is a promise
 * that the page has the row, so an unfiltered corpus would land the user on a section
 * where nothing is there — which reads as a broken page rather than an absent feature.
 */
export const DECISIONS_SETTING_ID = 'developer.decisions'

/**
 * The sub-agent task switch on the Decisions card's model-routing panel (the `tool_args`
 * scope; the id keeps the label it was first indexed under). Drawn only while
 * `decisions.model_route_derive` is on, so its entry is offered only then.
 */
export const SUB_AGENT_TASKS_SETTING_ID =
  'developer.also-send-tool-call-arguments-so-jev-can-flag-risky-calls'

/** The watching loop's consent switch. Its label follows the chosen judge, so the row
 *  carries this id (`data-setting-id`) for a link to find in either state. */
export const WATCHING_LOOP_SETTING_ID = 'developer.also-send-what-a-watching-loop-has-found'

const SCREENSHOTS_SETTING_ID = 'developer.also-send-screenshots-of-the-agent-s-browser-tab'

/** The switches the Decisions card draws in one point's panel, each with the point it needs. */
export const POINT_SWITCH_SETTINGS: ReadonlyMap<string, string> = new Map([
  [SUB_AGENT_TASKS_SETTING_ID, 'model.route'],
  ['developer.also-send-the-conversation-and-tool-call-inputs-so-jev-can-score-compaction', 'compaction.keep'],
  ['developer.also-send-snippets-of-recalled-memories-so-jev-can-drop-the-ones-that-do-not-help', 'memory.recall'],
  [WATCHING_LOOP_SETTING_ID, 'nudge.wake'],
  [SCREENSHOTS_SETTING_ID, 'browser.step'],
])

/**
 * Which of those switches the card draws for a consent answer: the ones whose point the
 * gateway lists, only while consent stands for the address in the settings, and the
 * screenshot switch only while outlines are on too.
 */
export function drawnPointSwitches(consentBody: unknown): ReadonlySet<string> {
  const { enabled, endpointMoved, withdrawn, browser, points } = readDecisions(consentBody, undefined)
  if (!enabled || endpointMoved || withdrawn) return new Set()
  const listed = new Set(points.map(point => point.id))
  return new Set([...POINT_SWITCH_SETTINGS].filter(([id, point]) => listed.has(point) && (id !== SCREENSHOTS_SETTING_ID || browser)).map(([id]) => id))
}

/**
 * Every registry id the Decisions card owns, the main toggle included.
 *
 * The card is one governed unit: `capabilities.decisions` withdraws every control on it,
 * so a search that knows the feature is denied must withhold the address field and
 * the credential row too. Withholding only the toggle left the rest reachable, and a
 * result row is a promise that the page has the control — landing a user on a
 * section where the card was never rendered reads as a broken page.
 *
 * Spelled out rather than derived, because the registry carries no source-file
 * field: `settingsSearchGovernance.test.ts` extracts `DecisionsCard.tsx` with the
 * real extractor and asserts every label it finds has its id in here, so a control
 * added to the card without a line here is a red test rather than a live leak.
 */
export const DECISIONS_SETTING_IDS: ReadonlySet<string> = new Set([
  DECISIONS_SETTING_ID,
  'developer.jev-api-key',
  'developer.earlier-conversation-one-decision-may-carry-in-characters',
  // The per-point consent switches. Declared in `settingsManual` because the card draws
  // them from one component labelled by scope, so the extractor cannot see them -- but
  // they are the card's rows and the fleet ceiling withdraws them with it.
  ...POINT_SWITCH_SETTINGS.keys(),
  // The judge provider and model selects in `DecisionsPointPanel.tsx`, the card's
  // detail half. The point panel only mounts when the card is rendered, so the
  // ceiling that withdraws the card also withdraws these -- a search hit here would
  // navigate to a section where neither the card nor the point panel is present.
  // `settingsSearchGovernance.test.ts` asserts the extractor finds them in that file.
  'developer.which-judge-answers',
  'developer.model-for-the-small-model-judge',
])

/**
 * Registry ids of the Feature Preview switch cards in `FeaturePreviewsSection.tsx`.
 * An LTS build draws none of them (RFC D12), so a search must not offer them.
 */
export const PREVIEW_FLAG_SETTING_IDS: ReadonlySet<string> = new Set([
  'developer.artifact-deploy',
  'developer.give-each-bot-its-own-slack-app-and-full-slack-tools',
  'developer.give-each-bot-its-own-wecom-bot-id-and-full-wecom-tools',
  'developer.explore',
  'developer.mcp-sign-in-by-kiro-crew',
  'developer.chat-on-a-crew',
  'developer.folder-conductor',
  'developer.agent-harness-for-worker-chats',
  'developer.visual-refresh',
  'developer.worker-status-under-the-reply',
  'developer.artifacts-via-crew-api',
  'developer.session-environments',
  'developer.kiro-managed-environments',
  'developer.ask-kiro-crew',
])

/** With `dashboard.tips_enabled` off the rail can drop Discovery, and `sub=discovery`
 *  then self-heals to the first group -- so an offered hit would land without its control. */
export const FEATURE_TIPS_SETTING_ID = 'chat.feature-tips'

export const FAVORITE_SESSIONS_SETTING_ID = 'chat.favorite-sessions'

/** Registry id of the About tab's one automatic-update switch (`utils/updateSwitches`). */
export const GATEWAY_AUTO_UPDATE_SETTING_ID = 'about.update-overnight'

/** The config key of Channels' switch, which `ChannelsSetting` draws only while it is on. */
export const CHANNELS_SWITCH_KEY = 'dashboard.channels_enabled'

/** The config key of the Slack tools switch, which Settings > Slack draws only while
 *  Connections offers the Slack card or the switch is already on. */
export const SLACK_TOOLS_SWITCH_KEY = 'slack.slack_mcp'

/** Registry ids of the Instances tab's two rows: RemoteCrewPanel draws the enable
 *  card only while remote crews are off, and the auto-connect switch only while on. */
export const ENABLE_REMOTE_CREWS_SETTING_ID = 'instances.enable-remote-crew-management'
/** Settings > Remote Crew's Remote Control card (manual entry in settingsManual.ts). */
const REMOTE_CONTROL_SETTING_ID = 'instances.remote-control'
/** Settings > Remote Crew's phone card, which a build without tailnet access removes. */
const PHONE_ACCESS_SETTING_ID = 'instances.phone-access'
/** Feature Previews > Kiro Managed Environments, drawn only where its sign-in values are set. */
const MANAGED_ENV_PREVIEW_SETTING_ID = 'developer.kiro-managed-environments'
export const AUTO_CONNECT_CREWS_SETTING_ID = 'instances.auto-connect-crews'

/** Registry id of "Reopen where I left off", which DisplayPanel draws only in the installed app. */
export const REOPEN_LAST_PAGE_SETTING_ID = 'general.reopen-where-i-left-off'
/** Registry id of "Touch screen layout", which DisplayPanel draws only on a touch-first device. */
export const TOUCH_LAYOUT_SETTING_ID = 'general.touch-screen-layout'
/** Registry id of the terminal's Ctrl+C / Ctrl+V switch, which DisplayPanel draws only off macOS. */
export const TERMINAL_CTRL_COPY_PASTE_SETTING_ID = 'display.ctrl-c-and-ctrl-v-copy-and-paste'
/** Registry id of "Show cursor motion", which ComputerUsePanel draws only while Computer Use
 *  is on and the gateway supports the overlay (macOS). */
export const SHOW_CURSOR_MOTION_SETTING_ID = 'computer-use.show-cursor-motion'

/** The governance answers the search needs, as the two surfaces resolve them. */
export interface SettingsSearchGovernance {
  /**
   * Whether the Decisions entry may be offered: true unless the ceiling is KNOWN to
   * withdraw it. Both surfaces resolve it as "the read has not succeeded, or it
   * succeeded and said `decisions_enabled === true`", so only a definite answer
   * withholds the row.
   */
  decisionsEnabled: boolean
  /**
   * Whether the Feature Tips entry may be offered. Same shape: true unless the
   * `['tipsStatus']` read SUCCEEDED and said `enabled_config === false`.
   */
  tipsEnabled: boolean
  /**
   * Whether About draws each update switch in this window, by the rule in
   * `utils/updateSwitches`. A hit for a switch it does not draw would land on
   * a tab with nothing there to flash.
   */
  updateSwitches: { app: boolean; gateway: boolean }
  /**
   * Whether the Kiro sign-in entry may be offered. False only once the config
   * schema read SUCCEEDED and this build's harness choices do not list KAS:
   * then no Kiro account tab exists. Omitted means offered.
   */
  kiroSignInOffered?: boolean
  /**
   * Whether remote crews are on, from the `['instances']` read: true once it
   * SUCCEEDED, false once it failed with `instances_disabled`. Omitted means
   * unknown, and both Instances rows are offered.
   */
  remoteCrewsEnabled?: boolean
  /**
   * Whether Channels is turned on (`dashboard.channels_enabled`), from the
   * `['kirocrewConfig']` read. Display > View draws Channels' switch only while it
   * is, because Channels is an opt-in the dashboard does not advertise, so its
   * entry is offered only once the read SUCCEEDED and said `true`.
   */
  channelsOn?: boolean
  /**
   * Whether Feature Previews draws the Kiro Managed Environments switch: the gateway's
   * `managed_env_available` on the `['kirocrewConfig']` read (the cached answer counts).
   * The row is also drawn while the stored `crew_client` switch is on, which
   * `settingEntryOffered` reads itself, so the entry is offered in either case.
   */
  managedEnvAvailable?: boolean
  /**
   * Whether Settings > Slack draws the Slack tools switch, from the `['slack-config']`
   * read that page itself renders from: the server says Connections offers the Slack
   * card (`slack_mcp_card`) or the switch is already on. `false` only on a read that
   * SUCCEEDED and said neither; `undefined` (no answer) keeps the entry.
   */
  slackToolsShown?: boolean
  /**
   * Whether Remote Crew draws the Remote Control card: the `['remote-control']`
   * read SUCCEEDED and said the setting is on or the relay is running. The card
   * is drawn only then, so its entry is offered only then, as `channelsOn` is.
   */
  remoteControlShown?: boolean
  /**
   * Whether Settings > Chat > Sessions draws Default Approval Mode: the shared
   * approval-mode gate (`useCanSetApprovalModes`). `false` withholds the entry,
   * so a teammate is not sent to a row that is not drawn for them.
   */
  approvalModesShown?: boolean
  /**
   * Whether this viewer can see the phone card, which is the owner's alone. `false`
   * only once the gateway said the viewer is not the owner; `undefined` keeps the entry.
   */
  phoneAccessShown?: boolean
  /**
   * Whether Display > Terminal draws the Terminal panel switch: the host owner outside
   * a relayed Remote Crew pane (`useTerminalHostOwner`). `false` withholds the entry.
   */
  terminalSwitchShown?: boolean
  /**
   * Whether Settings > Computer Use can draw Show cursor motion. `false` once the
   * `['computer-use-config']` read SUCCEEDED and said the host has no driver
   * (`supported`) or no overlay (`cursor_motion_supported`). `undefined` (no
   * answer, before that read) keeps the entry. Whether Computer Use is on does not
   * withhold it, as on main.
   */
  cursorMotionShown?: boolean
  /**
   * Whether `decisions.model_route_derive` is on, from the `['kirocrewConfig']` read:
   * the Decisions card draws the sub-agent task switch only while it is. A config-only
   * opt-in the dashboard does not advertise, so, as with `channelsOn`, the entry is
   * offered only once the read SUCCEEDED and said `true`.
   */
  modelRouteDeriveOn?: boolean
  /**
   * Which of the Decisions card's per-point switches its panels draw, from the
   * `['decisionsConsent']` read (`drawnPointSwitches`). `undefined` (no answer yet, or a
   * reader the route refuses) offers none: the result would open a panel without the switch.
   */
  decisionsSwitchesDrawn?: ReadonlySet<string>
}

/**
 * Whether *entry* may be OFFERED by a search right now.
 *
 * Withheld on a KNOWN denial only. A read that failed is not a withdrawal: nothing has
 * been denied, and reporting the setting as absent would be a stronger claim than the
 * dashboard can make. The entry stays, and the card it leads to says the read failed —
 * that card is the surface with somewhere to put the message, which a search result row
 * is not.
 *
 * Deliberately NOT the card's own posture. The card withholds itself on an unresolved
 * answer because it carries the egress switch and must not offer a write it cannot
 * ground; a search row grants nothing and only navigates. Making them identical is what
 * produced the state where a broken config read left the card visible-and-faded while
 * the search insisted the setting did not exist.
 */
export function settingEntryOffered(
  entry: SettingEntry,
  governance: SettingsSearchGovernance,
): boolean {
  if (PREVIEW_FLAG_SETTING_IDS.has(entry.id) && previewFlagsLocked()) return false
  // By tab too: a row with no configKey (the default picker) still opens that tab.
  if (entry.tab === 'session-environments' || entry.configKey?.startsWith('session_environments.')) {
    return readPreviewFlag(PREVIEW_SESSION_ENVIRONMENTS)
  }
  // Display > Explore is drawn only while the Explore preview is on.
  if (entry.configKey === 'dashboard.milestones_enabled') return readPreviewFlag(PREVIEW_EXPLORE)
  // Chat > Sessions draws Start New Chats in conductor mode in every build that offers conductor mode.
  if (entry.configKey === 'dashboard.new_chat_crew_mode') return crewModeEnabled()
  // Chat > Side panel draws Auto-Open Board in Side Panel in every build that offers conductor mode.
  if (entry.configKey === 'dashboard.auto_open_conductor_board') return crewModeEnabled()
  // Slack > Behavior draws Always use conductor mode wherever conductor mode is offered.
  if (entry.configKey === 'slack.conductor_mode') return crewModeEnabled()
  if (entry.id === REOPEN_LAST_PAGE_SETTING_ID) return isStandaloneDisplay()
  if (entry.id === TOUCH_LAYOUT_SETTING_ID) return isTouchFirst()
  if (entry.id === FAVORITE_SESSIONS_SETTING_ID) return !isRelayedPane()
  if (entry.id === FEATURE_TIPS_SETTING_ID) return governance.tipsEnabled
  // About draws it where either updater owns the install.
  if (entry.id === GATEWAY_AUTO_UPDATE_SETTING_ID) return governance.updateSwitches.gateway || governance.updateSwitches.app
  if (entry.id === KIRO_SIGN_IN_SETTING_ID) return governance.kiroSignInOffered !== false
  if (entry.id === ENABLE_REMOTE_CREWS_SETTING_ID) return governance.remoteCrewsEnabled !== true
  if (entry.id === AUTO_CONNECT_CREWS_SETTING_ID) return governance.remoteCrewsEnabled !== false
  if (entry.configKey === CHANNELS_SWITCH_KEY) return governance.channelsOn === true
  if (entry.id === REMOTE_CONTROL_SETTING_ID) return governance.remoteControlShown === true
  if (entry.id === PHONE_ACCESS_SETTING_ID) return governance.phoneAccessShown !== false && !isOverviewBuiltinSuppressed('tailnet-mobile')
  if (entry.configKey === 'dashboard.default_approval_mode') return governance.approvalModesShown !== false
  if (entry.configKey === 'dashboard.terminal.enabled') return governance.terminalSwitchShown !== false
  // Feature Previews draws Kiro Managed Environments where its sign-in values are set
  // or the stored switch is on (so it can be turned off); the LTS check above still wins.
  if (entry.id === MANAGED_ENV_PREVIEW_SETTING_ID) {
    return governance.managedEnvAvailable === true || readPreviewFlag(PREVIEW_CREW_CLIENT)
  }
  if (entry.id === TERMINAL_CTRL_COPY_PASTE_SETTING_ID) return !isMac
  if (entry.id === SHOW_CURSOR_MOTION_SETTING_ID) return governance.cursorMotionShown !== false
  if (entry.configKey === SLACK_TOOLS_SWITCH_KEY) return governance.slackToolsShown !== false
  if (POINT_SWITCH_SETTINGS.has(entry.id) && !governance.decisionsSwitchesDrawn?.has(entry.id)) return false
  // A Decisions row too, so the ceiling below still withdraws it.
  if (entry.id === SUB_AGENT_TASKS_SETTING_ID) {
    return governance.modelRouteDeriveOn === true && governance.decisionsEnabled
  }
  if (!DECISIONS_SETTING_IDS.has(entry.id)) return true
  return governance.decisionsEnabled
}

export function localizedSettingLabel(entry: SettingEntry): string {
  const base = entry.labelKey ? i18nT(entry.labelKey) : entry.label
  return entry.labelKey && entry.labelSuffix ? `${base} (${entry.labelSuffix})` : base
}

/** Separators fuzzyMatch treats as word boundaries, normalized to spaces so the
 *  whole-word predicate below sees "auto-approve" and "auto approve" alike. */
const SEPARATORS_RE = /[-_/.:\\|]+/g

/**
 * A keyword hit that deserves label rank: the query starts the keyword or
 * starts one of its later words (hyphen/underscore/etc. count as word breaks,
 * matching fuzzyMatch's own separator set — so "speech" promotes on
 * "text-to-speech"). Scattered subsequences through a keyword do NOT qualify —
 * they stay in the discounted corpus tier, or synonym lists would become a
 * noise amplifier instead of a precision tool.
 *
 * Scored 1 point under the raw fuzzy score: a curated synonym ranks WITH
 * labels but a row whose LABEL is the term wins an exact-score tie (query
 * "theme" → the Theme setting above Mode-with-keyword-'theme'; the name-based
 * tiebreak would otherwise pick alphabetically).
 */
function keywordRankScore(query: string, kws: readonly string[] | undefined): { score: number; keyword?: string } {
  if (!kws) return { score: 0 }
  const q = query.toLowerCase().replace(SEPARATORS_RE, ' ')
  let best = 0
  let keyword: string | undefined
  for (const kw of kws) {
    const k = kw.toLowerCase().replace(SEPARATORS_RE, ' ')
    if (!(k.startsWith(q) || k.includes(' ' + q))) continue
    const m = fuzzyMatch(query, kw)
    if (m && m.score > best) { best = m.score; keyword = kw }
  }
  return best > 0 ? { score: best - 1, keyword } : { score: 0 }
}

/**
 * Score one registry entry against a query, or `null` for no match at all.
 *
 * `includeTab` (default true) adds the tab key and its localized display name
 * as matchable parts; tab-scoped searches pass `false` so the (constant) tab
 * name cannot produce or distort hits within the tab.
 */
export function scoreSettingEntry(
  query: string,
  entry: SettingEntry,
  opts: { includeTab?: boolean } = {},
): SettingEntryScore | null {
  const localizedLabel = localizedSettingLabel(entry)
  const kws = FORMER_NAME_KEYS[entry.id]
    ? [...(SETTINGS_KEYWORDS[entry.id] ?? []), i18nT(FORMER_NAME_KEYS[entry.id])]
    : SETTINGS_KEYWORDS[entry.id]

  const localizedLabelMatch = fuzzyMatch(query, localizedLabel)
  const labelScore = Math.max(
    localizedLabel !== entry.label ? fuzzyMatch(query, entry.label)?.score ?? 0 : 0,
    localizedLabelMatch?.score ?? 0,
  )
  const synonym = keywordRankScore(query, kws)
  const indices = localizedLabelMatch?.indices ?? []
  if (labelScore > 0 && labelScore >= synonym.score) {
    return { score: labelScore, indices, localizedLabel, tier: 'label' }
  }
  if (synonym.score > 0) {
    return { score: synonym.score, indices, localizedLabel, tier: 'synonym', matchedKeyword: synonym.keyword }
  }
  // Corpus tier: best single-part hit, discounted — and only for parts that
  // CONTAIN the query. fuzzyMatch still provides the score (so a hit at a
  // word boundary outranks one mid-word), but the containment gate is what
  // keeps a 40-word description from matching every 4-letter query as a
  // scattered subsequence. See the module comment.
  const q = query.trim().toLowerCase()
  const parts: string[] = []
  // Tip and on-row help together, as one part: both are words the row
  // explains itself with, wherever they render.
  const help = settingHelpText(entry)
  if (help) parts.push(help)
  if (kws) parts.push(...kws)
  if (opts.includeTab !== false) {
    parts.push(entry.tab)
    parts.push(settingsTabLabel(entry.tab))
  }
  let corpus = 0
  let corpusPart = ''
  for (const part of parts) {
    if (!part.toLowerCase().includes(q)) continue
    const m = fuzzyMatch(query, part)
    if (m && m.score > corpus) { corpus = m.score; corpusPart = part }
  }
  if (corpus <= 0) return null
  return {
    score: Math.max(1, Math.round(corpus * 0.6)), indices, localizedLabel, tier: 'corpus',
    matchedKeyword: kws?.includes(corpusPart) ? corpusPart : undefined,
  }
}
