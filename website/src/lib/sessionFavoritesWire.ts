/**
 * The language-free half of `sessionFavorites.ts`: the `dashboard.session_favorites`
 * wire shape, the server's limits and the Settings link. Kept apart so a module that
 * only types or links favorites (the dashboard-config type, the sidebar header, the
 * session menu) does not import the labelling code, which reads the active language.
 */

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
  /** Absolute directory the chat starts in, set only with `agent_kind: 'template'`
   *  so an agent template that project's own spec defines is the one that runs;
   *  '' = where a plain New starts. */
  project: string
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
  label: '', agent: '', agent_kind: '', model: '', reasoning_effort: '', memory_mode: '', project: '',
}
