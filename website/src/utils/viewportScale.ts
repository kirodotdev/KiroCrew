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
 *  steps aside for a pinch compares against `pageScale()`, not against 1.
 *
 *  The pinch stays off: `minimum-scale` equals `maximum-scale`, `user-scalable=no`
 *  is kept, and `utils/pageZoom.ts` still cancels the WebKit gesture.
 *
 *  The desktop app never comes here: it has native zoom over `window.zoomAPI`
 *  (`hooks/useZoom.ts`), so the two never stack.
 */

import { registerModuleStateReset } from '../lib/moduleStateReset'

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

/** The page scale this module set, as a factor (1 = none). `visualViewport.scale`
 *  reads this factor when nobody pinched, so code that asks "did the person pinch
 *  the page?" divides by it first (`userPinchScale`). */
export function pageScale(): number {
  return appliedFactor
}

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

/** Test seam: forget the shipped content read from the page. */
export function __resetViewportScaleForTests(): void {
  baseContent = null
  appliedFactor = 1
}
registerModuleStateReset(__resetViewportScaleForTests)
