/**
 * The one window event a guide link press uses to show its notice
 * (`GuideLinkNotice`), and the opener a link outside the guide's provider uses
 * to reach it. A leaf module, so the guide context imports no component.
 */
import type { GuideLinkRefusal } from './guideLinks'
import type { ErrorReport } from '../utils/errorReport'

export const GUIDE_LINK_NOTICE_EVENT = 'kc:guide-link-notice'

/** Why a press opened nothing: a refusal, or `load_failed` when the guide
 *  engine chunk would not load (a reload fixes it, not a setting). */
export type GuideLinkNoticeReason = GuideLinkRefusal | 'load_failed'

/** Show the guide link notice for *reason*. With *failure*, the gateway refused
 *  the press (a failed request), so the notice is an error and carries the
 *  request's report when the journal holds one; without, this tab's own check
 *  said no before anything was asked. */
export function announceGuideLinkNotice(reason: GuideLinkNoticeReason, failure?: { report?: ErrorReport }): void {
  window.dispatchEvent(new CustomEvent(GUIDE_LINK_NOTICE_EVENT, { detail: { reason, failure } }))
}

/**
 * A press on a guide link rendered outside the guide's provider (the
 * notification region) reaches the provider through this one registered
 * opener, called from the press's own click handler. Not a window event: any
 * script in the window could dispatch one without a press.
 */
let opener: ((href: string) => void) | null = null

/** The guide provider registers its `openLink` here; the return unregisters it. */
export function registerGuideLinkOpener(fn: (href: string) => void): () => void {
  opener = fn
  return () => { if (opener === fn) opener = null }
}

/** Hand a press on *href* to this window's guide provider. False when there is none. */
export function requestGuideLinkOpen(href: string): boolean {
  if (!opener) return false
  opener(href)
  return true
}
