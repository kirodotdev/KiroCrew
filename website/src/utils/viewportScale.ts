/** Page scale for a touch browser, set through the viewport meta.
 *
 *  A phone browser has no zoom a page can drive, and pinch zoom is off on purpose
 *  (the page-zoom section of `website/docs/narrow-viewport.md`). So Settings >
 *  Display > Zoom Level scales the page by rewriting the viewport meta's scale
 *  keys: `initial-scale`, `minimum-scale` and `maximum-scale` all set to the
 *  factor, and `width=device-width` dropped. The browser then lays the page out
 *  on a viewport `1 / factor` as wide and as tall and draws it `factor` times
 *  larger: the same thing its own zoom does. `innerHeight` and `dvh` read the
 *  smaller viewport, so the shell frame fits the screen with no compensation.
 *
 *  `width=device-width` must go: with it the layout viewport stays the device
 *  size and the scaled shell ends below the visible screen. CSS `zoom` on `#root`
 *  is not used either: it scales `100dvh` and `innerHeight`-sized panels past the
 *  screen. Both are measured as controls in `scripts/capture-viewport-scale.mjs`
 *  (Playwright 1.58 Chromium, mobile, 390x844).
 *
 *  `visualViewport.scale` reads the factor while nobody pinches, so code that
 *  steps aside for a pinch reads `userPinchScale()`, not the raw scale.
 *
 *  The pinch stays off: `minimum-scale` equals `maximum-scale`, `user-scalable=no`
 *  is kept, and `utils/pageZoom.ts` still cancels the WebKit gesture.
 *
 *  The desktop app never comes here: it has native zoom over `window.zoomAPI`
 *  (`hooks/useZoom.ts`), so the two never stack.
 */

import { registerModuleStateReset } from '../lib/moduleStateReset'
import { deepActiveElement, isTypingElement } from './editableTarget'

/** This browser's choice, in percent. Saved on this browser only. */
export const VIEWPORT_SCALE_KEY = 'kc-viewport-scale'

/** Steps of the touch-browser ladder, in percent. Below 100 is left out: the
 *  ask is a bigger page, not a smaller one. Above 200 is left out: at 390 CSS px
 *  wide, 200% already lays the shell out on 195px. */
export const VIEWPORT_SCALE_STEPS = [100, 110, 125, 150, 175, 200] as const
export const VIEWPORT_SCALE_MIN = VIEWPORT_SCALE_STEPS[0]
export const VIEWPORT_SCALE_MAX = VIEWPORT_SCALE_STEPS[VIEWPORT_SCALE_STEPS.length - 1]

const SCALE_KEYS = new Set(['width', 'initial-scale', 'minimum-scale', 'maximum-scale'])

/** The meta content `index.html` shipped, read once before the first rewrite. */
let baseContent: string | null = null
/** The factor the meta was last set to (1 when it was never rewritten). */
let appliedFactor = 1

/** `visualViewport.scale` with the page scale taken out: 1 means no pinch. Code
 *  that steps aside for a pinch (the keyboard lift, the drawer swipes) reads this,
 *  not the raw scale, or it would treat every Zoom Level above 100% as a pinch. */
export function userPinchScale(): number {
  const scale = typeof window !== 'undefined' ? window.visualViewport?.scale : undefined
  return typeof scale === 'number' ? scale / appliedFactor : 1
}

function viewportMeta(): HTMLMetaElement | null {
  if (typeof document === 'undefined') return null
  return document.querySelector<HTMLMetaElement>('meta[name="viewport"]')
}

export function clampViewportScale(pct: number): number {
  if (!Number.isFinite(pct)) return VIEWPORT_SCALE_MIN
  return Math.min(VIEWPORT_SCALE_MAX, Math.max(VIEWPORT_SCALE_MIN, Math.round(pct)))
}

/** The next ladder step above (`1`) or below (`-1`) `pct`. A value between two
 *  steps (a typed 130) moves to the neighbouring step, never back onto itself. */
export function stepViewportScale(pct: number, dir: 1 | -1): number {
  if (dir === 1) return VIEWPORT_SCALE_STEPS.find(s => s > pct) ?? VIEWPORT_SCALE_MAX
  return [...VIEWPORT_SCALE_STEPS].reverse().find(s => s < pct) ?? VIEWPORT_SCALE_MIN
}

/** The viewport content for `pct`: the shipped content at 100, else the shipped
 *  keys other than width and the scales, plus the three scales set to the factor. */
export function viewportContentFor(base: string, pct: number): string {
  if (pct === 100) return base
  const factor = String(pct / 100)
  const kept = base.split(',').map(s => s.trim()).filter(Boolean)
    .filter(part => !SCALE_KEYS.has(part.split('=')[0].trim().toLowerCase()))
  const scales = ['initial-scale', 'minimum-scale', 'maximum-scale'].map(key => key + '=' + factor)
  return [...scales, ...kept].join(', ')
}

/** Apply `pct` to the viewport meta. 100 restores the shipped content exactly. */
export function applyViewportScale(pct: number): void {
  const meta = viewportMeta()
  if (!meta) return
  if (baseContent === null) baseContent = meta.getAttribute('content') ?? ''
  const clamped = clampViewportScale(pct)
  const next = viewportContentFor(baseContent, clamped)
  if (meta.getAttribute('content') !== next) meta.setAttribute('content', next)
  appliedFactor = clamped / 100
}

/** How far `visualViewport.scale` may drift from the page scale and still count
 *  as held (the same margin the keyboard readers use). */
const SCALE_TOLERANCE = 0.01
/** How long after `orientationchange` the rotation check keeps watching. */
const ROTATION_SETTLE_MS = 1000
/** The share of the screen's height the visible page keeps with no keyboard. A
 *  phone keyboard leaves about half or less; browser bars take far less. */
const KEYBOARD_FREE_SHARE = 0.65

/** A soft keyboard is on screen: a text field has focus and the visible page is
 *  much shorter than the screen. Measured in screen points (`visualViewport` CSS px
 *  times its scale), so a dropped page scale does not change the answer. Closing
 *  the keyboard with Android's Back keeps the focus, so focus alone is not enough.
 *  With no screen size to compare against, focus alone counts, as before. A
 *  floating or undocked keyboard (iPad, some Android keyboards) does not shrink
 *  the visible page, so it reads as closed here. */
function keyboardOpen(vv: VisualViewport | null | undefined): boolean {
  if (!isTypingElement(deepActiveElement())) return false
  const sw = window.screen?.width
  const sh = window.screen?.height
  if (!vv || !sw || !sh || !vv.width || !vv.height) return true
  const scale = typeof vv.scale === 'number' && vv.scale > 0 ? vv.scale : 1
  // A keyboard does not change the width, so the width says which side of the
  // screen is the height now.
  const width = vv.width * scale
  const screenHeight = Math.abs(width - sw) <= Math.abs(width - sh) ? sh : sw
  return vv.height * scale < screenHeight * KEYBOARD_FREE_SHARE
}

/** After a rotation, put the page scale back when the browser dropped it.
 *
 *  A browser may pick its own scale when the phone turns (WebKit refits the page
 *  to the new width), and the viewport meta is written only when Zoom Level
 *  changes, so nothing else would set it again. Each rotation opens a check that
 *  runs on `orientationchange`, on every `visualViewport` resize and once more
 *  `ROTATION_SETTLE_MS` later. A resize that still reads the saved scale does not
 *  close it: the browser may drop the scale on a later resize. The check closes
 *  after one corrective write, or at the deadline when the scale held. The write
 *  sets the meta a hair off and then to the real scale, because a browser applies
 *  a viewport meta only when its content changes.
 *
 *  The check waits while two fingers are down (a pinch is the person's, not the
 *  rotation's) and while a soft keyboard is on screen (the keyboard code reads
 *  the scale at that moment). The resize that the closing keyboard fires runs it
 *  then, even when the field keeps focus.
 *
 *  Returns the teardown. */
export function installViewportScaleRotationReapply(): () => void {
  if (typeof window === 'undefined') return () => {}
  const vv = window.visualViewport
  let pending = false
  let pastDeadline = false
  let touches = 0
  let frame = 0
  let settle = 0

  const check = () => {
    if (!pending || touches > 1 || keyboardOpen(vv)) return
    const scale = vv?.scale
    const meta = viewportMeta()
    if (appliedFactor === 1 || typeof scale !== 'number' || !meta || baseContent === null) {
      pending = false
      return
    }
    if (Math.abs(scale / appliedFactor - 1) <= SCALE_TOLERANCE) {
      // Held so far. Keep watching until the deadline; a later resize may drop it.
      if (pastDeadline) pending = false
      return
    }
    // One write per rotation: a browser that refuses the scale must not loop.
    pending = false
    const pct = Math.round(appliedFactor * 100)
    meta.setAttribute('content', viewportContentFor(baseContent, pct - 0.1))
    cancelAnimationFrame(frame)
    // The real content is read when the frame runs, not now: a Zoom Level change
    // in between (applyViewportScale) must win over the scale this rotation saw.
    frame = requestAnimationFrame(() => {
      frame = 0
      if (baseContent === null) return
      viewportMeta()?.setAttribute('content', viewportContentFor(baseContent, Math.round(appliedFactor * 100)))
    })
  }
  // A browser may fire the rotation's resize before `orientationchange`, so the
  // look at the deadline stands in for a resize that never comes.
  const onRotate = () => {
    pending = true
    pastDeadline = false
    check()
    clearTimeout(settle)
    settle = window.setTimeout(() => { pastDeadline = true; check() }, ROTATION_SETTLE_MS)
  }
  const onResize = () => check()
  const onTouches = (e: TouchEvent) => { touches = e.touches.length; if (touches < 2) check() }

  window.addEventListener('orientationchange', onRotate)
  vv?.addEventListener('resize', onResize)
  // Capture phase: a component that stops a touch event must not leave the count stale.
  for (const type of ['touchstart', 'touchend', 'touchcancel'] as const) {
    document.addEventListener(type, onTouches, { passive: true, capture: true })
  }
  return () => {
    cancelAnimationFrame(frame)
    clearTimeout(settle)
    window.removeEventListener('orientationchange', onRotate)
    vv?.removeEventListener('resize', onResize)
    for (const type of ['touchstart', 'touchend', 'touchcancel'] as const) {
      document.removeEventListener(type, onTouches, { capture: true })
    }
  }
}

/** Test seam: forget the shipped content read from the page. */
export function __resetViewportScaleForTests(): void {
  baseContent = null
  appliedFactor = 1
}
registerModuleStateReset(__resetViewportScaleForTests)
