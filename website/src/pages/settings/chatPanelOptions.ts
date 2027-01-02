/**
 * Settings ▸ Chat's option tables, numeric bounds and the config shapes its
 * controls read and patch. Plain data and narrowing helpers; `ChatPanel.tsx` and
 * its `useChatPanel*` hooks import from here.
 */
import type { MemoryMode } from '../chat/ChatSettings'
import { ROLE_SLUGS, TECH_SLUGS } from '../../lib/profileOptions'
import { i18nT } from '../../i18n/t'
import { AUTO_LANGUAGE, SUPPORTED_LANGUAGES, languageLabel } from '../../i18n/languages'

/**
 * Option labels are FUNCTIONS, not module-level arrays.
 *
 * Every `*_LABELS` array below used to be a module-level const, which is evaluated
 * once at import: an `i18nT()` call there would freeze whatever language was active
 * at boot and never re-resolve. Each resolver is called in the render body instead
 * (`optionLabels={roleLabels()}`), so a language switch re-reads the catalog.
 *
 * Each list stays POSITIONALLY paired with its `*_OPTIONS` array — `SettingsSelect`
 * matches a label to a value by index — so entries must be added and reordered in
 * lockstep.
 */
export const RESTORE_OPTIONS = ['15', '30', '60', '120', '360', '720', '1440', '0']
/** Duration abbreviations are left verbatim (locale-aware unit formatting is Phase 4
 *  territory); only the `'0'` sentinel's label is prose. It reuses the in-chat
 *  settings popover's key — same setting, same option, one string to translate. */
export function restoreLabels(): string[] {
  return ['15m', '30m', '1h', '2h', '6h', '12h', '24h', i18nT('pages.settings.chatPanel.no_limit')]
}
/** How often the feature-video cache readout re-reads while the panel is open. */
export const FEATURE_VIDEO_POLL_MS = 15_000

/** Presets for `session.autocompact_pct`, then the `custom` row that opens a typed
 *  field. The write path refuses anything outside 5-90 (AUTOCOMPACT_PCT_MIN/MAX in
 *  the config schema), so the typed field clamps to the same range before saving. */
export const COMPACT_PRESETS = ['20', '40', '60', '70', '80', '90']
export const COMPACT_CUSTOM = 'custom'
export const COMPACT_OPTIONS = [...COMPACT_PRESETS, COMPACT_CUSTOM]
export const AUTOCOMPACT_PCT_MIN = 5
export const AUTOCOMPACT_PCT_MAX = 90
export const AUTOCOMPACT_PCT_DEFAULT = 70
export function compactLabels(): string[] {
  return [
    '20%', '40%', '60%', `70% (${i18nT('components.jobForm.default')})`, '80%', '90%',
    i18nT('pages.settings.chatPanel.auto_compact_custom'),
  ]
}
/** The select row for a stored threshold: its preset, or `custom` for any other value. */
export function compactSelectValue(pct: number): string {
  const s = String(pct)
  return COMPACT_PRESETS.includes(s) ? s : COMPACT_CUSTOM
}
/** Clamp a typed threshold into the range the server accepts. */
export function clampAutocompactPct(n: number): number {
  return Math.min(AUTOCOMPACT_PCT_MAX, Math.max(AUTOCOMPACT_PCT_MIN, n))
}

/** Bounds of `session.idle_compaction_min_context_pct`, the same pair the loader
 *  clamps to (IDLE_COMPACTION_MIN_CONTEXT_PCT_MIN/MAX in config/sections_limits.py).
 *  The write path clamps a value outside them and returns a clamp notice, so the
 *  field sends what was typed and shows what was saved. */
export const IDLE_COMPACTION_MIN_PCT_MIN = 40
export const IDLE_COMPACTION_MIN_PCT_MAX = 90
export const IDLE_COMPACTION_MIN_PCT_DEFAULT = 50

// The order of `config.sections.COMPACTION_METHODS`; the backend's PATCH
// allowlist accepts exactly these values. Each label is one catalog value
// (Native's carries its own default marker), so no translation is glued together.
export const COMPACTION_METHOD_OPTIONS = ['native', 'soft']
export function compactionMethodLabels(): string[] {
  return [
    i18nT('pages.settings.chatPanel.compaction_method_native'),
    i18nT('pages.settings.chatPanel.compaction_method_soft'),
  ]
}

// About You — slugs shared with onboarding step 2 and context.py's prompt maps.
export const ROLE_OPTIONS = ['', ...ROLE_SLUGS]
export function roleLabels(): string[] {
  return [
    i18nT('pages.settings.chatPanel.not_set'),
    i18nT('pages.settings.chatPanel.developer'),
    i18nT('pages.settings.chatPanel.ux_designer'),
    i18nT('pages.settings.chatPanel.product_manager'),
    i18nT('pages.settings.chatPanel.data_ml'),
    i18nT('pages.settings.chatPanel.it_ops'),
    i18nT('pages.settings.chatPanel.other'),
  ]
}
export const TECH_OPTIONS = ['', ...TECH_SLUGS]
export function techLabels(): string[] {
  return [
    i18nT('pages.settings.chatPanel.not_set'),
    i18nT('pages.settings.chatPanel.i_write_code'),
    i18nT('pages.settings.chatPanel.somewhat'),
    i18nT('pages.settings.chatPanel.not_technical'),
  ]
}

export const SOFT_STOP_MIN = 0.5
export const SOFT_STOP_MAX = 60
export const SOFT_STOP_DEFAULT = 10.0

/** `agent.chat_turn_timeout_secs` bounds and default, mirroring
 *  config/sections.py CHAT_TURN_TIMEOUT_MIN / _MAX and the field default. */
export const TURN_LIMIT_MIN = 300
export const TURN_LIMIT_MAX = 86400
export const TURN_LIMIT_DEFAULT = 14400

/** `dashboard.title_refresh_every_turns`: 0 is the built-in schedule, any other
 *  value is MIN..MAX (config/sections.py TITLE_REFRESH_EVERY_TURNS_MIN / _MAX). */
export const TITLE_REFRESH_PATH = 'dashboard.title_refresh_every_turns'
export const TITLE_REFRESH_ENABLED_PATH = 'dashboard.title_refresh_enabled'
export const BACKGROUND_COMPACTION_PATH = 'session.background_compaction'
export const TITLE_REFRESH_MIN = 4
export const TITLE_REFRESH_MAX = 1000

/** `dashboard.title_instructions`: how a dashboard chat's auto-title should read,
 *  `''` for the built-in instructions. The gateway serves the built-in text and
 *  the length cap. */
export const TITLE_INSTRUCTIONS_PATH = 'dashboard.title_instructions'

/** `session.max_per_creator` bounds and default, mirroring
 *  config/sections_limits.py MAX_PER_CREATOR_MIN / _MAX and the field default. */
export const SESSIONS_PER_CREATOR_PATH = 'session.max_per_creator'
export const SESSIONS_PER_CREATOR_MIN = 10
export const SESSIONS_PER_CREATOR_MAX = 450
export const SESSIONS_PER_CREATOR_DEFAULT = 50

/** `agent.optimizer_instructions`: Optimize prompt's rewrite instructions, `''` for the
 *  built-in ones. The gateway serves the built-in text and the length cap. */
export const OPTIMIZER_INSTRUCTIONS_PATH = 'agent.optimizer_instructions'

/** The agent Optimize prompt's session starts on (`dashboard/handlers/optimizer.py`). */
export const OPTIMIZER_AGENT = 'kirocrew-lite'

/** The loader's own reading of a cadence: zero or below is the built-in schedule,
 *  1-3 rises to the minimum, anything above the ceiling is capped. A save sends
 *  this value, so what the row shows after a save is what the loader runs: the
 *  PATCH gate stores any 0-1000 and leaves 1-3 to the loader. */
export function normalizeTitleRefresh(n: number): number {
  if (!(n > 0)) return 0
  return Math.min(TITLE_REFRESH_MAX, Math.max(TITLE_REFRESH_MIN, Math.round(n)))
}

export type CompletionKeepMode = 'head' | 'tail' | 'both'
export const COMPLETION_KEEP_OPTIONS: CompletionKeepMode[] = ['head', 'tail', 'both']

export type VerbosityLevel = 'default' | 'concise' | 'answer_only'
export const VERBOSITY_OPTIONS: VerbosityLevel[] = ['default', 'concise', 'answer_only']
/** Retired levels and the level each now means; mirrors the backend's alias map. */
const LEGACY_VERBOSITY: Record<string, VerbosityLevel> = { ultra: 'answer_only' }

export const MEMORY_MODE_OPTIONS: MemoryMode[] = ['persistent', 'incognito', 'temporary']
export const DEFAULT_MEMORY_MODE_PATH = 'dashboardConfig.default_memory_mode'
// The New Session Folders placeholder's example root. A home-relative path reads
// the same on every platform, and the server expands `~` before it validates.
export const FOLDER_ROOT_EXAMPLE = '~/chats'

export function memoryModeLabels(): string[] {
  return [
    i18nT('settings.chat.defaultMemoryMode.persistent'),
    i18nT('components.welcomeView.incognito'),
    i18nT('components.welcomeView.temporary'),
  ]
}

/** What each mode does with memory, on its row in the open menu. Incognito and
 *  Temporary use the words of the sidebar's New menu. */
export function memoryModeNotes(): string[] {
  return [
    i18nT('settings.chat.defaultMemoryMode.persistent_note'),
    i18nT('pages.chatSidebar.incognito_hint'),
    i18nT('pages.chatSidebar.temporary_hint'),
  ]
}

export function asMemoryMode(value: unknown): MemoryMode {
  return MEMORY_MODE_OPTIONS.includes(value as MemoryMode)
    ? value as MemoryMode
    : 'persistent'
}

/**
 * Narrow a persisted `dashboard.verbosity` to a level this Select can render.
 *
 * The config loader reads the field with a plain `.get()` and does not type-check
 * it, so a hand-edited or migrated `config.json` can put any JSON there — e.g.
 * `{"dashboard": {"verbosity": {}}}` — and the GET response hands that object
 * straight to the UI. `?? 'default'` guards only null/undefined, so an object
 * would flow into SimpleSelect's `triggerFallback`
 * (`optionLabels?.[options.indexOf(value)] ?? (value || '—')`): `indexOf` misses,
 * the object is truthy, and React throws on rendering it as a child — taking the
 * whole Chat settings page down rather than degrading one row.
 */
export function asVerbosity(value: unknown): VerbosityLevel {
  if (typeof value === 'string' && Object.prototype.hasOwnProperty.call(LEGACY_VERBOSITY, value)) return LEGACY_VERBOSITY[value]
  return VERBOSITY_OPTIONS.includes(value as VerbosityLevel)
    ? (value as VerbosityLevel)
    : 'default'
}
/**
 * `dashboard.preferred_language` choices: `''` (auto, reply in the user's
 * language) and then the dashboard's own UI languages, so each option reuses
 * that language's endonym. The backend accepts exactly these codes
 * (`config.sections.PREFERRED_LANGUAGES`); the dev-only pseudolocale is not a
 * language anyone replies in, so it is never offered.
 */
export const PREFERRED_LANGUAGE_OPTIONS: string[] = [
  AUTO_LANGUAGE,
  ...SUPPORTED_LANGUAGES.filter(l => !l.devOnly).map(l => l.code),
]
export function preferredLanguageLabels(): string[] {
  return PREFERRED_LANGUAGE_OPTIONS.map(code =>
    code === AUTO_LANGUAGE ? i18nT('pages.settings.chatPanel.preferred_language_auto') : languageLabel(code),
  )
}
/** Narrow a persisted `dashboard.preferred_language` to an option this Select can
 *  render; anything else (a hand-edited value, a non-string) reads as auto. */
export function asPreferredLanguage(value: unknown): string {
  return typeof value === 'string' && PREFERRED_LANGUAGE_OPTIONS.includes(value) ? value : AUTO_LANGUAGE
}
export function completionKeepLabels(): string[] {
  return [
    i18nT('pages.settings.chatPanel.head_preserve_start_of_stream'),
    i18nT('pages.settings.chatPanel.tail_preserve_end_final_summary'),
    i18nT('pages.settings.chatPanel.both_head_tail_with_truncation_marker'),
  ]
}
export const COMPLETION_KEEP_CHARS_MIN = 0
// Mirrors RESULT_FILE_MAX_BYTES on the backend (handlers/core.py _EDITABLE_CONFIG).
export const COMPLETION_KEEP_CHARS_MAX = 512000
export const COMPLETION_KEEP_CHARS_DEFAULT = 3000

/** What PATCH returns beside the config when it clamped the value it was sent. */
export type ClampNotice = { requested: number; stored: number; min: number; max: number }

/** The kinds `spawn_run`'s `task_kind` names; mirrors the backend's `config.sections.TASK_KINDS`. */
export type TaskKind = 'coding' | 'research' | 'writing' | 'review'
/** Each kind's own sub-agent role (`subagent_<kind>`) in `agent.role_models` / `agent.role_efforts`. */
type TaskKindRoles = { [K in TaskKind as `subagent_${K}`]?: string }

/** Shape of the kirocrewConfig query payload this panel reads and patches. */
export type KirocrewConfigShape = {
  session?: {
    autocompact_pct?: number
    background_compaction?: boolean
    compact_wait_secs?: number
    max_per_creator?: number
    idle_compaction?: boolean
    idle_compaction_min_context_pct?: number
    compaction_method?: string
  }
  session_summary?: { enabled?: boolean }
  agent?: {
    acp_backend?: string
    model?: string
    role_models?: { background?: string; subagent?: string; optimizer?: string } & TaskKindRoles
    role_efforts?: { background?: string; subagent?: string; optimizer?: string } & TaskKindRoles
    optimizer_instructions?: string
    reasoning_effort?: string
    soft_stop_budget_secs?: number
    chat_turn_timeout_secs?: number
    completion_keep?: CompletionKeepMode
    completion_keep_chars?: number
    fallback_model?: string
    refusal_fallback_model?: string
  }
  dashboard?: { user_role?: string; user_role_other?: string; user_technical_level?: string; prevent_sleep?: boolean; warm_task_brief?: boolean; title_refresh_enabled?: boolean; title_refresh_every_turns?: number; title_instructions?: string }
}
