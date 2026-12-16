import { useEffect } from 'react'
import { whenIdle } from '../lib/whenIdle'

/** How long a theme picker waits for an idle moment before readying the packs. */
const PREWARM_IDLE_TIMEOUT_MS = 2000

/**
 * Call from a theme picker with `useTheme().prewarmThemeSheets`: once the page
 * is idle, every installed pack is readied for its first switch. It runs again
 * when the installed packs change. A context without the function does nothing.
 */
export function useThemeSheetsPrewarm(prewarm: (() => void) | undefined): void {
  useEffect(() => (prewarm ? whenIdle(prewarm, PREWARM_IDLE_TIMEOUT_MS) : undefined), [prewarm])
}
