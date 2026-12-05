/**
 * The one window event a guide link press uses to show its notice
 * (`GuideLinkNotice`). A leaf module, so the guide context can announce it
 * without importing the component.
 */
import type { GuideLinkRefusal } from './guideLinks'

export const GUIDE_LINK_NOTICE_EVENT = 'kc:guide-link-notice'

/** Show the guide link notice for *reason*. */
export function announceGuideLinkNotice(reason: GuideLinkRefusal): void {
  window.dispatchEvent(new CustomEvent(GUIDE_LINK_NOTICE_EVENT, { detail: { reason } }))
}
