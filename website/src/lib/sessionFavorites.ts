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

/** '' = the person's Default Memory Mode, as for a plain New; a favorite never forces persistent. */
export type FavoriteMemoryMode = '' | 'incognito' | 'temporary'
export type FavoriteAgentKind = '' | 'member' | 'template'

/** One favorite as it travels the config wire. */
export interface SessionFavorite {
  /** Shown in the menu; '' = the menu shows `favoriteSummary` instead. */
  label: string
  /** Agent template or Bot; '' = the default agent. */
  agent: string
  /** 'member' for a Bot, 'template' for an agent template, '' = name-only resolution. */
  agent_kind: FavoriteAgentKind
  /** Model as the model picker names it; '' = the usual default. */
  model: string
  /** One of the canonical levels; '' = the model's own default. */
  reasoning_effort: string
  memory_mode: FavoriteMemoryMode
}

/** Most favorites the server keeps (`SESSION_FAVORITES_MAX`). */
export const SESSION_FAVORITES_MAX = 20
/** Longest label the server keeps (`SESSION_FAVORITE_LABEL_MAX_LEN`). */
export const SESSION_FAVORITE_LABEL_MAX_LEN = 80

/** Settings ▸ Chat ▸ Favorite sessions, scrolled to the favorites editor. */
export const SESSION_FAVORITES_SETTINGS_PATH = '/settings/chat/favorite-sessions?highlight=chat.favorite-sessions'
/** The search param "Save as favorite" opens that page with: the session to copy. */
export const FAVORITE_FROM_PARAM = 'favorite_from'
/** The search param "Add a favorite…" opens that page with: open an empty form once. */
export const FAVORITE_ADD_PARAM = 'add'
/** That page with a new favorite's form open. */
export const SESSION_FAVORITES_ADD_PATH = `${SESSION_FAVORITES_SETTINGS_PATH}&${FAVORITE_ADD_PARAM}=1`

export const EMPTY_FAVORITE: SessionFavorite = {
  label: '', agent: '', agent_kind: '', model: '', reasoning_effort: '', memory_mode: '',
}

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
export function favoriteSummary(favorite: SessionFavorite, agentLabel?: (name: string) => string): string {
  const parts = [
    favorite.agent ? (agentLabel?.(favorite.agent) ?? favorite.agent) : '',
    favorite.model,
    favorite.reasoning_effort ? effortLabel(favorite.reasoning_effort) : '',
    memoryModeShort(favorite.memory_mode),
  ].filter(Boolean)
  return parts.join(' · ')
}

/** The menu row's text: its own label, else its summary. */
export function favoriteRowLabel(favorite: SessionFavorite): string {
  return favorite.label || favoriteSummary(favorite)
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
    ? { reason: favoritesQ.error instanceof Error ? favoritesQ.error.message : '', retry: () => { void favoritesQ.refetch() }, retrying: favoritesQ.isFetching }
    : null
  return { favorites, loaded: favoritesQ.isSuccess, loadFailure }
}
