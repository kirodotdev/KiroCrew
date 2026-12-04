/**
 * `dashboard.session_favorites`: saved ways to start a chat, listed under
 * "New chat with favorite" in the Sessions create menu and edited in
 * Settings ▸ Chat ▸ Favorite sessions. Mirrors the backend
 * `config/sections_dashboard_favorites.py`; the server validates every field,
 * this module only reads, labels and builds them.
 */
import { useQuery } from '@tanstack/react-query'
import { fetchDashboardConfig } from '../api/dashboardConfigQuery'
import { EFFORT_LEVELS, effortLabel } from './effort'
import { i18nT } from '../i18n/t'
import { reportForError, type ErrorReport } from '../utils/errorReport'
import { EMPTY_FAVORITE, type FavoriteAgentKind, type SessionFavorite } from './sessionFavoritesWire'

export {
  EMPTY_FAVORITE, FAVORITE_FROM_PARAM, SESSION_FAVORITE_LABEL_MAX_LEN, SESSION_FAVORITES_MAX,
  SESSION_FAVORITES_SETTINGS_PATH,
} from './sessionFavoritesWire'
export type { FavoriteAgentKind, FavoriteMemoryMode, SessionFavorite } from './sessionFavoritesWire'

/** What the menu reads from the shared `['dashboardConfig']` query. */
interface FavoritesConfig {
  session_favorites?: SessionFavorite[]
}

function memoryModeShort(mode: string): string {
  if (mode === 'incognito') return i18nT('components.welcomeView.incognito')
  if (mode === 'temporary') return i18nT('components.welcomeView.temporary')
  return ''
}

/**
 * `agent · model · effort · mode`, leaving out what the favorite does not set:
 * the default agent, the default model, the model's own effort and the Default
 * Memory Mode are implied. A favorite always sets at least one of them (the server
 * refuses one that sets none).
 */
export function favoriteSummary(favorite: SessionFavorite, agentLabel?: (name: string) => string, kindShown?: ReadonlySet<string>): string {
  return [...summaryWhat(favorite, agentLabel, kindShown), ...summaryHow(favorite)].filter(Boolean).join(' · ')
}

/**
 * The agent names the list saves under more than one kind, such as a Bot and an
 * agent template of one name. Their rows also name the kind: without it, two
 * rows could read the same and start different agents.
 */
export function agentNamesNeedingKind(favorites: readonly SessionFavorite[]): ReadonlySet<string> {
  const kinds = new Map<string, Set<string>>()
  for (const f of favorites) {
    if (f.agent) kinds.set(f.agent, (kinds.get(f.agent) ?? new Set()).add(f.agent_kind))
  }
  return new Set([...kinds].filter(([, k]) => k.size > 1).map(([name]) => name))
}

function kindLabel(kind: FavoriteAgentKind): string {
  if (kind === 'member') return i18nT('pages.settings.chatPanel.session_favorites_kind_bot')
  if (kind === 'template') return i18nT('pages.settings.chatPanel.session_favorites_kind_template')
  return ''
}

/** What the favorite starts: its agent (and its kind, when *kindShown* names
 *  that agent) and its model. */
function summaryWhat(favorite: SessionFavorite, agentLabel?: (name: string) => string, kindShown?: ReadonlySet<string>): string[] {
  const agent = favorite.agent ? (agentLabel?.(favorite.agent) ?? favorite.agent) : ''
  const kind = favorite.agent && kindShown?.has(favorite.agent) ? kindLabel(favorite.agent_kind) : ''
  return [agent, kind, favorite.model]
}

/** How it runs: its effort and Memory Mode. */
function summaryHow(favorite: SessionFavorite): string[] {
  return [favorite.reasoning_effort ? effortLabel(favorite.reasoning_effort) : '', memoryModeShort(favorite.memory_mode)]
}

/** The menu row's text: its own label, else its summary. *kindShown*: see
 *  `agentNamesNeedingKind`. */
export function favoriteRowLabel(favorite: SessionFavorite, kindShown?: ReadonlySet<string>): string {
  return favorite.label || favoriteSummary(favorite, undefined, kindShown)
}

/**
 * A list row's two lines. A labelled favorite shows its summary under the
 * label. An unlabelled one puts agent · model on the first line and
 * effort · mode on the second, so two favorites that differ only in effort or
 * Memory Mode still read differently. `detail` is '' when there is nothing
 * for the second line. *kindShown*: see `agentNamesNeedingKind`.
 */
export function favoriteRowLines(favorite: SessionFavorite, agentLabel?: (name: string) => string, kindShown?: ReadonlySet<string>): { title: string; detail: string } {
  if (favorite.label) return { title: favorite.label, detail: favoriteSummary(favorite, agentLabel, kindShown) }
  const what = summaryWhat(favorite, agentLabel, kindShown).filter(Boolean).join(' · ')
  const how = summaryHow(favorite).filter(Boolean).join(' · ')
  return what ? { title: what, detail: how } : { title: how, detail: '' }
}

/** The slice of a session row a favorite is saved from. */
export interface FavoriteSource {
  agent?: string
  agent_kind?: FavoriteAgentKind
  model?: string
  reasoning_effort?: string
  memory_mode?: string
}

/** A favorite that starts a chat the way *source* is set up now. */
export function favoriteFromSession(source: FavoriteSource): SessionFavorite {
  return {
    ...EMPTY_FAVORITE,
    agent: source.agent ?? '',
    agent_kind: source.agent ? (source.agent_kind ?? '') : '',
    // An explicit Auto is kept: it is not the default model when one is set.
    model: source.model ?? '',
    // A favorite keeps a canonical level (the server's rule); a level only one
    // harness offers starts the form on the default instead.
    reasoning_effort: (EFFORT_LEVELS as readonly string[]).includes(source.reasoning_effort ?? '') ? source.reasoning_effort ?? '' : '',
    // Only Incognito or Temporary overrides the default; a persistent session saves
    // as "follow the default", so the favorite never forces persistent memory.
    memory_mode: source.memory_mode === 'incognito' || source.memory_mode === 'temporary' ? source.memory_mode : '',
  }
}

/** Whether *favorite* sets anything a plain New chat would not (the server's own rule). */
export function favoriteSetsSomething(favorite: SessionFavorite): boolean {
  return !!(favorite.agent || favorite.model || favorite.reasoning_effort || favorite.memory_mode)
}

/** Why the favorites could not be read, and the way to try again. */
export interface FavoritesLoadFailure {
  /** The read's own error text, '' when it gave none. */
  reason: string
  /** The read's structured report (endpoint, status, code), for a hand-off
   *  whose notice shows a generic translation instead of `reason`. */
  report: ErrorReport | undefined
  retry: () => void
  retrying: boolean
}

/** The saved favorites. `loadFailure` is set while the read failed, so a caller
 *  can tell a failure from an empty list. */
export function useSessionFavorites(): { favorites: SessionFavorite[]; loaded: boolean; loadFailure: FavoritesLoadFailure | null } {
  const favoritesQ = useQuery<FavoritesConfig>({
    queryKey: ['dashboardConfig'],
    queryFn: fetchDashboardConfig,
    staleTime: 30_000,
  })
  const favorites = Array.isArray(favoritesQ.data?.session_favorites) ? favoritesQ.data.session_favorites : []
  const loadFailure = favoritesQ.isError
    ? { reason: favoritesQ.error instanceof Error ? favoritesQ.error.message : '', report: reportForError(favoritesQ.error), retry: () => { void favoritesQ.refetch() }, retrying: favoritesQ.isFetching }
    : null
  return { favorites, loaded: favoritesQ.isSuccess, loadFailure }
}
