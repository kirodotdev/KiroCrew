/**
 * The one window event a guide link press uses to show its notice
 * (`GuideLinkNotice`), and the one a link outside the guide's provider uses to
 * reach it. A leaf module, so the guide context imports no component.
 */
import type { GuideLinkRefusal } from './guideLinks'

export const GUIDE_LINK_NOTICE_EVENT = 'kc:guide-link-notice'

/** Show the guide link notice for *reason*. */
export function announceGuideLinkNotice(reason: GuideLinkRefusal): void {
  window.dispatchEvent(new CustomEvent(GUIDE_LINK_NOTICE_EVENT, { detail: { reason } }))
}

/** A press on a guide link rendered outside the guide's provider (the
 *  notification region): the provider in this window answers it. */
export const GUIDE_LINK_OPEN_EVENT = 'kc:guide-link-open'

/** Ask this window's guide provider to open *href*. False when none answered. */
export function requestGuideLinkOpen(href: string): boolean {
  const event = new CustomEvent(GUIDE_LINK_OPEN_EVENT, { detail: { href }, cancelable: true })
  return !window.dispatchEvent(event)
}
