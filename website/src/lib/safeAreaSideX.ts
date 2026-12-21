import { registerModuleStateReset } from './moduleStateReset'

let sidePx: number | null = null
let bound = false
registerModuleStateReset(() => { sidePx = null })

/**
 * The full left and right safe-area insets, summed in px. Phone side-panel
 * overlays clear the shell's side insets and reserve any rail as padding.
 * Apply the panel minimum to the window width, then subtract both parts.
 *
 * Measured through a throwaway probe because `env()` cannot be read from script.
 * Memoized, and invalidated on the events that can change it.
 */
export function safeAreaSideX(): number {
  if (typeof document === 'undefined') return 0
  if (!bound) {
    bound = true
    const invalidate = () => { sidePx = null }
    addEventListener('resize', invalidate)
    addEventListener('orientationchange', invalidate)
  }
  if (sidePx != null) return sidePx
  const probe = document.createElement('div')
  // Per property, not one cssText blob: the i18n gate reads a sentence-shaped
  // literal as copy (see safeAreaLeft in hooks/useDrawerSwipe.ts).
  const s = probe.style
  s.position = 'fixed'
  s.top = '0'
  s.left = '0'
  s.width = '0'
  s.height = '0'
  s.paddingLeft = 'env(safe-area-inset-left)'
  s.paddingRight = 'env(safe-area-inset-right)'
  s.boxSizing = 'content-box'
  s.visibility = 'hidden'
  document.body.appendChild(probe)
  const width = probe.getBoundingClientRect().width
  probe.remove()
  sidePx = Number.isFinite(width) ? Math.max(0, width) : 0
  return sidePx
}
