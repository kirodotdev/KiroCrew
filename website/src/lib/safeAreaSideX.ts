import { useSyncExternalStore } from 'react'
import { registerModuleStateReset } from './moduleStateReset'

const insetEvents = ['resize', 'orientationchange'] as const
let sidePx: number | null = null
let bound = false
const invalidate = () => { sidePx = null }
registerModuleStateReset(invalidate)

function bindInvalidation() {
  if (bound) return
  bound = true
  // Clear the shared memo before any of the window listeners reads it.
  for (const type of insetEvents) window.addEventListener(type, invalidate, true)
}

function subscribe(onChange: () => void) {
  bindInvalidation()
  // iOS can fire orientationchange before env() reports the turned insets, so
  // read again on the next frame too.
  let frame = 0
  const onEvent = () => {
    onChange()
    cancelAnimationFrame(frame)
    frame = requestAnimationFrame(() => { invalidate(); onChange() })
  }
  for (const type of insetEvents) window.addEventListener(type, onEvent)
  return () => {
    cancelAnimationFrame(frame)
    for (const type of insetEvents) window.removeEventListener(type, onEvent)
  }
}

export function useSafeAreaSideX(): number {
  return useSyncExternalStore(subscribe, safeAreaSideX, () => 0)
}

/**
 * The side insets the shell clears (`--safe-area-shell-left` + `-right`,
 * design-tokens.css), summed in px: the width the window has and the shell's
 * content does not. A status rail is not in it, since content runs under the
 * rail and only the top bars clear it.
 *
 * Measured through a throwaway probe because `env()` cannot be read from script.
 * Memoized, and invalidated on the events that can change it.
 */
export function safeAreaSideX(): number {
  if (typeof document === 'undefined') return 0
  bindInvalidation()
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
  s.paddingLeft = 'var(--safe-area-shell-left)'
  s.paddingRight = 'var(--safe-area-shell-right)'
  s.boxSizing = 'content-box'
  s.visibility = 'hidden'
  document.body.appendChild(probe)
  const width = probe.getBoundingClientRect().width
  probe.remove()
  sidePx = Number.isFinite(width) ? Math.max(0, width) : 0
  return sidePx
}
