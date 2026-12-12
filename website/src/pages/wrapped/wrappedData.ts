/** The Wrapped year totals (`GET /api/usage/wrapped`) and the small bits of
 *  state around showing them. */
import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'

export interface WrappedModel { model: string; turns: number; share: number }
export interface WrappedData {
  year: number
  turns: number
  hours: number
  credits: number
  on_their_own: number
  on_their_own_share: number
  models: WrappedModel[]
  busiest_day: string
  busiest_sessions: number
  usual_sessions: number
  active_days: number
  weekly_hours: number[]
  first_day: string
}

export const WRAPPED_YEAR = 2026
export const CARD_COUNT = 5

export const wrappedQuery = {
  queryKey: ['wrapped', WRAPPED_YEAR],
  queryFn: () => api.usageWrapped(WRAPPED_YEAR) as Promise<WrappedData>,
  staleTime: 10 * 60_000,
}

/** `claude-opus-4.5` -> `Claude Opus 4.5`. A model id is stored text, shown as
 *  is apart from its casing; the empty id is the folded remainder. */
export function modelLabel(id: string): string {
  if (!id) return i18nT('pages.wrapped.model_other')
  return id.split('-').map(p => (/^\d/.test(p) ? p : p.charAt(0).toUpperCase() + p.slice(1))).join(' ')
}

/** A `YYYY-MM-DD` local day as a Date at local midnight (not UTC midnight,
 *  which shows the day before west of UTC). */
export function localDay(iso: string): Date | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso)
  return m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])) : null
}

const SEEN_KEY = 'kirocrew.wrapped.seen'
export const bannerSeen = () => { try { return localStorage.getItem(SEEN_KEY) === String(WRAPPED_YEAR) } catch { return false } }
export const markBannerSeen = () => { try { localStorage.setItem(SEEN_KEY, String(WRAPPED_YEAR)) } catch { /* storage refused: the banner shows again next visit */ } }

export type WrappedOpen = { view: 'story' } | { view: 'share'; mode: 'one' | 'all'; card?: number }
export const OPEN_EVENT = 'kirocrew:open-wrapped'
export function openWrapped(detail: WrappedOpen) {
  window.dispatchEvent(new CustomEvent<WrappedOpen>(OPEN_EVENT, { detail }))
}
