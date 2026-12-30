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
import { pathBasename, stripTrailingSeparators } from '../utils/pathBasename'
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
export function favoriteSummary(favorite: SessionFavorite, agentLabel?: (name: string) => string, clashes?: FavoriteClashes): string {
  return [...summaryWhat(favorite, agentLabel, clashes), ...summaryHow(favorite)].filter(Boolean).join(' · ')
}

/** What a shown list's rows add so that two of them never read the same and
 *  start different chats (`favoriteClashes`). */
export interface FavoriteClashes {
  /** Agent names saved under more than one kind (a Bot and an agent template of
   *  one name): their rows also name the kind. */
  kinds: ReadonlySet<string>
  /** Projects whose folder name another saved project shares (two checkouts
   *  named `service`): their rows show the whole path, not the folder. */
  paths: ReadonlySet<string>
}

const projectFolder = (project: string) => pathBasename(stripTrailingSeparators(project))

/** Where *favorites* would read alike but start different chats. */
export function favoriteClashes(favorites: readonly SessionFavorite[]): FavoriteClashes {
  const kinds = groupDistinct(favorites, f => f.agent, f => f.agent_kind)
  const folders = groupDistinct(favorites, f => (f.project ? projectFolder(f.project) : ''), f => f.project)
  const shared = (groups: Map<string, Set<string>>) => [...groups].filter(([, values]) => values.size > 1)
  return {
    kinds: new Set(shared(kinds).map(([name]) => name)),
    paths: new Set(shared(folders).flatMap(([, projects]) => [...projects])),
  }
}

/** The distinct values of *favorites* under each non-empty key. */
function groupDistinct(favorites: readonly SessionFavorite[], key: (f: SessionFavorite) => string, value: (f: SessionFavorite) => string): Map<string, Set<string>> {
  const groups = new Map<string, Set<string>>()
  for (const f of favorites) {
    const k = key(f)
    if (k) groups.set(k, (groups.get(k) ?? new Set()).add(value(f)))
  }
  return groups
}

function kindLabel(kind: FavoriteAgentKind): string {
  if (kind === 'member') return i18nT('pages.settings.chatPanel.session_favorites_kind_bot')
  if (kind === 'template') return i18nT('pages.settings.chatPanel.session_favorites_kind_template')
  return ''
}

/** What the favorite starts: its agent (and its kind, when *clashes* names
 *  that agent), the folder of the project it starts in (the whole path, when
 *  *clashes* names it), and its model. */
function summaryWhat(favorite: SessionFavorite, agentLabel?: (name: string) => string, clashes?: FavoriteClashes): string[] {
  const agent = favorite.agent ? (agentLabel?.(favorite.agent) ?? favorite.agent) : ''
  const kind = favorite.agent && clashes?.kinds.has(favorite.agent) ? kindLabel(favorite.agent_kind) : ''
  const project = !favorite.project ? '' : clashes?.paths.has(favorite.project) ? favorite.project : projectFolder(favorite.project)
  return [agent, kind, project, favorite.model]
}

/** How it runs: its effort and Memory Mode. */
function summaryHow(favorite: SessionFavorite): string[] {
  return [favorite.reasoning_effort ? effortLabel(favorite.reasoning_effort) : '', memoryModeShort(favorite.memory_mode)]
}

/** The menu row's text: its own label, else its summary. *clashes*: see
 *  `favoriteClashes`. */
export function favoriteRowLabel(favorite: SessionFavorite, clashes?: FavoriteClashes): string {
  return favorite.label || favoriteSummary(favorite, undefined, clashes)
}

/**
 * A list row's two lines. A labelled favorite shows its summary under the
 * label. An unlabelled one puts agent · model on the first line and
 * effort · mode on the second, so two favorites that differ only in effort or
 * Memory Mode still read differently. `detail` is '' when there is nothing
 * for the second line. *clashes*: see `favoriteClashes`.
 */
export function favoriteRowLines(favorite: SessionFavorite, agentLabel?: (name: string) => string, clashes?: FavoriteClashes): { title: string; detail: string } {
  if (favorite.label) return { title: favorite.label, detail: favoriteSummary(favorite, agentLabel, clashes) }
  const what = summaryWhat(favorite, agentLabel, clashes).filter(Boolean).join(' · ')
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
  project?: string
}

/** What a session row alone cannot say about its agent. */
export interface FavoriteAgentScope {
  /** The name an agent-less chat is stamped with (`default_template_stamp`), '' unknown. */
  defaultTemplate: string
  /** The agent templates the source session resolves from its project (the
   *  project's own spec, which shadows a global one of the same name), as that
   *  session's catalog lists them; null when it could not be read. */
  projectTemplates: ReadonlySet<string> | null
}

/** A favorite that starts a chat the way *source* is set up now.
 *
 *  An agent-less New chat carries the default template's name as its agent, and
 *  may run in a per-chat session folder: neither was picked. The default stamp
 *  is saved as "the default agent", so the favorite follows a later change of
 *  default, and the project is kept only for a template the session resolves
 *  from its project, the one case the template needs that directory to be the
 *  one that runs. Any other directory would make every chat the favorite starts
 *  reuse this chat's. */
export function favoriteFromSession(source: FavoriteSource, scope: FavoriteAgentScope): SessionFavorite {
  const template = source.agent_kind === 'template'
  // A template the session resolves from its project is that project's own spec,
  // even when it shares the default's name: it is kept with its project.
  const fromProject = template && !!source.agent && !!scope.projectTemplates?.has(source.agent)
  const stamped = template && !fromProject && !!scope.defaultTemplate && source.agent === scope.defaultTemplate
  const agent = stamped ? '' : source.agent ?? ''
  const projectOnly = !!agent && fromProject
  return {
    ...EMPTY_FAVORITE,
    agent,
    agent_kind: agent ? (source.agent_kind ?? '') : '',
    // An explicit Auto is kept: it is not the default model when one is set.
    model: source.model ?? '',
    // A favorite keeps a canonical level (the server's rule); a level only one
    // harness offers starts the form on the default instead.
    reasoning_effort: (EFFORT_LEVELS as readonly string[]).includes(source.reasoning_effort ?? '') ? source.reasoning_effort ?? '' : '',
    // Only Incognito or Temporary overrides the default; a persistent session saves
    // as "follow the default", so the favorite never forces persistent memory.
    memory_mode: source.memory_mode === 'incognito' || source.memory_mode === 'temporary' ? source.memory_mode : '',
    project: projectOnly ? source.project ?? '' : '',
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
