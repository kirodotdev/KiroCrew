/**
 * `app.show`: the controls an installed app declares a guide may point at
 * (`contributes.guideTargets`), found on the app's own page.
 *
 * An app's routed page is drawn in the dashboard's own document (`AppHost`),
 * so the host wraps it in a root that adds no box (`display: contents`) and
 * carries `data-guide-untrusted` (nothing on the page can pose as a dashboard
 * control, `guideMarkers.ts`) and registers it as `appRoot` under the app's
 * name. The app marks a declared control with the SDK's `useGuideTarget(id)`,
 * which registers it as `appTarget` under the app name its host provider
 * gave it, never one the page chose. A guide step finds `[app, id]` only
 * inside that app's own root, and only when exactly one copy is shown.
 *
 * This lookup is a correctness check, so a guide points at the control the
 * app meant. The fence is the gateway: it starts an `app.show` only for a
 * target the named app's manifest declares (`guide_app_show.py`).
 *
 * A leaf module (the registry only), so the SDK can import it without the guide.
 */
import type { RefCallback } from 'react'
import { closestRegistered, ownedRef, registeredCopies } from '../uiLocations/targetRegistry'
import { GUIDE_UNTRUSTED_ATTR } from './guideMarkers'

/** The attribute naming the app whose page a guide root holds (tests, debugging). */
export const GUIDE_APP_ATTR = 'data-guide-app'

/** A declared target id, as the manifest grammar allows (`manifest_guide_targets.py`). */
export const APP_TARGET_ID_RE = /^[a-z][a-z0-9_.-]{0,63}$/
/** An app name, as the installer's name contract allows (`manifest_names.py`). */
export const APP_NAME_RE = /^(?=.{1,128}$)[a-z0-9]+(?:-[a-z0-9]+)*$/

/** The registry id of *app*'s target *id*: one string, so no app can name another's. */
export function appTargetKey(app: string, id: string): string {
  return JSON.stringify([app, id])
}

/** The props of the root `AppHost` draws around an app's routed page while the preview is on. */
export function guideAppRootProps(app: string): { [GUIDE_UNTRUSTED_ATTR]: ''; [GUIDE_APP_ATTR]: string; ref: RefCallback<Element> } {
  return { [GUIDE_UNTRUSTED_ATTR]: '', [GUIDE_APP_ATTR]: app, ref: ownedRef('appRoot', app) }
}

/** The ref that registers one declared control of *app*; a malformed name or id registers nothing. */
export function appTargetRef(app: string, id: string): RefCallback<Element> | undefined {
  if (!APP_NAME_RE.test(app) || !APP_TARGET_ID_RE.test(id)) return undefined
  return ownedRef('appTarget', appTargetKey(app, id))
}

function shownBox(el: HTMLElement): boolean {
  if (el.closest('[hidden], [inert]')) return false
  const style = window.getComputedStyle(el)
  if (style.visibility === 'hidden' || style.display === 'none') return false
  const r = el.getBoundingClientRect()
  return r.width > 0 && r.height > 0
}

/** The app root *el* belongs to, when nothing else untrusted lies between them. */
function ownRoot(el: HTMLElement): { el: HTMLElement; id: string } | null {
  const root = closestRegistered(el, 'appRoot')
  if (!root) return null
  // Rendered markdown or a file preview inside the app's page is its own untrusted content.
  return el.closest(`[${GUIDE_UNTRUSTED_ATTR}]`) === root.el ? root : null
}

/**
 * Whether *el* is a declared app control the person can see: registered as
 * `appTarget`, inside the root of the app it was registered for, and drawn.
 * The guide's `isDisplayed` refuses everything under an untrusted root; this
 * is the one exception, for the control the app itself marked.
 */
export function isShownAppTarget(el: HTMLElement | null): el is HTMLElement {
  if (!el || !el.isConnected) return false
  const root = ownRoot(el)
  if (!root) return false
  return isRegisteredFor(el, root.id) && shownBox(el)
}

function isRegisteredFor(el: HTMLElement, app: string): boolean {
  const own = closestRegistered(el, 'appTarget')
  if (!own || own.el !== el) return false
  try {
    const parsed: unknown = JSON.parse(own.id)
    return Array.isArray(parsed) && parsed[0] === app
  } catch {
    return false
  }
}

/** How many copies of *app*'s target *id* are shown: only one can be pointed at. */
export function shownAppTargets(app: string, id: string): number {
  return registeredCopies('appTarget', appTargetKey(app, id)).filter(isShownAppTarget).length
}

/** The ONE shown copy of *app*'s target *id*, or null when none or several are shown. */
export function findAppTarget(app: string, id: string): HTMLElement | null {
  if (!APP_NAME_RE.test(app) || !APP_TARGET_ID_RE.test(id)) return null
  const shown = registeredCopies('appTarget', appTargetKey(app, id)).filter(isShownAppTarget)
  return shown.length === 1 ? shown[0] : null
}
