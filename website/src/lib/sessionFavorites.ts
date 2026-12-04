/**
 * `dashboard.session_favorites`: saved ways to start a chat, listed under
 * "New chat with favorite" in the Sessions create menu and edited in
 * Settings ▸ Chat ▸ Favorite sessions. Mirrors the backend
 * `config/sections_dashboard_favorites.py`; the server validates every field,
 * this module only reads, labels and builds them.
 */
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import { fetchDashboardConfig } from '../api/dashboardConfigQuery'
import { configuredAcpBackend, type AcpBackendConfig } from '../api/acpBackend'
import { EFFORT_LEVELS, effortLabel } from './effort'
import { i18nT } from '../i18n/t'

export type FavoriteMemoryMode = 'persistent' | 'incognito' | 'temporary'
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
  /** Harness (an `agent.acp_backend` id) the model was picked on; '' = any harness. */
  backend: string
}

/** Most favorites the server keeps (`SESSION_FAVORITES_MAX`). */
export const SESSION_FAVORITES_MAX = 20
/** Longest label the server keeps (`SESSION_FAVORITE_LABEL_MAX_LEN`). */
export const SESSION_FAVORITE_LABEL_MAX_LEN = 80

/** Settings ▸ Chat ▸ Favorite sessions, scrolled to the favorites editor. */
export const SESSION_FAVORITES_SETTINGS_PATH = '/settings/chat/favorite-sessions?highlight=chat.favorite-sessions'
/** The search param "Save as favorite" opens that page with: the session to copy. */
export const FAVORITE_FROM_PARAM = 'favorite_from'

export const EMPTY_FAVORITE: SessionFavorite = {
  label: '', agent: '', agent_kind: '', model: '', reasoning_effort: '', memory_mode: 'persistent', backend: '',
}

/** What the menu reads from the shared `['dashboardConfig']` query. */
interface FavoritesConfig {
  session_favorites?: SessionFavorite[]
}

function memoryModeShort(mode: FavoriteMemoryMode): string {
  if (mode === 'incognito') return i18nT('components.welcomeView.incognito')
  if (mode === 'temporary') return i18nT('components.welcomeView.temporary')
  return ''
}

/**
 * `agent · model · effort · mode`, leaving out what the favorite does not set:
 * the default agent, the default model, the model's own effort and persistent
 * memory are implied. A favorite always sets at least one of them (the server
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
export function favoriteRowLabel(favorite: SessionFavorite, agentLabel?: (name: string) => string): string {
  return favorite.label || favoriteSummary(favorite, agentLabel)
}

/**
 * Whether the favorite's model was picked on a harness other than the active
 * one. Model ids are per harness, so starting it would be refused (or land on
 * a different model); the menu disables the row and says why instead. A
 * favorite with no model, or one saved with no harness, fits any harness.
 */
export function favoriteHarnessMismatch(favorite: SessionFavorite, activeHarness: string | undefined): boolean {
  return !!favorite.model && !!favorite.backend && !!activeHarness && favorite.backend !== activeHarness
}

/** The harness a favorite saved now records: the active one when it pins a model. */
export function favoriteHarnessFor(model: string, activeHarness: string | undefined): string {
  return model && activeHarness ? activeHarness : ''
}

/** The slice of a session row a favorite is saved from. */
export interface FavoriteSource {
  agent?: string
  agent_kind?: FavoriteAgentKind
  model?: string
  reasoning_effort?: string
  memory_mode?: FavoriteMemoryMode
}

/** A favorite that starts a chat the way *source* is set up now. */
export function favoriteFromSession(source: FavoriteSource, activeHarness: string | undefined): SessionFavorite {
  const model = source.model && source.model !== 'auto' ? source.model : ''
  return {
    ...EMPTY_FAVORITE,
    agent: source.agent ?? '',
    agent_kind: source.agent ? (source.agent_kind ?? '') : '',
    model,
    // A favorite keeps a canonical level (the server's rule); a backend's own
    // level (one only that harness offers) starts the form on the default instead.
    reasoning_effort: (EFFORT_LEVELS as readonly string[]).includes(source.reasoning_effort ?? '') ? source.reasoning_effort ?? '' : '',
    memory_mode: source.memory_mode ?? 'persistent',
    backend: favoriteHarnessFor(model, activeHarness),
  }
}

/** Whether *favorite* sets anything a plain New chat would not (the server's own rule). */
export function favoriteSetsSomething(favorite: SessionFavorite): boolean {
  return !!(favorite.agent || favorite.model || favorite.reasoning_effort || favorite.memory_mode !== 'persistent')
}

/** The saved favorites and the harness that is active now. */
export function useSessionFavorites(): { favorites: SessionFavorite[]; activeHarness: string | undefined; loaded: boolean } {
  const favoritesQ = useQuery<FavoritesConfig>({
    queryKey: ['dashboardConfig'],
    queryFn: fetchDashboardConfig,
    staleTime: 30_000,
  })
  const harnessQ = useQuery<AcpBackendConfig, Error, string>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
    select: configuredAcpBackend,
  })
  const favorites = Array.isArray(favoritesQ.data?.session_favorites) ? favoritesQ.data.session_favorites : []
  return { favorites, activeHarness: harnessQ.data, loaded: favoritesQ.isSuccess }
}
