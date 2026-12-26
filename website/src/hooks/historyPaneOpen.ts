import { useEffect } from 'react'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/** How many Older Sessions panes are open now: the sidebar's, a flyout's, a drawer's. */
let open = 0

/** Test seam: no pane is open, as at load. */
export function __resetOpenHistoryPanesForTests(): void {
  open = 0
}
registerModuleStateReset(__resetOpenHistoryPanesForTests)

/**
 * Whether anyone can see the Older Sessions list. The gateway builds it from every saved
 * chat, so a pushed `history` refresh re-reads it only then; opening the pane reads it.
 */
export const historyPaneIsOpen = (): boolean => open > 0

/** Counts this pane while it is *isOpen*. */
export function useCountOpenHistoryPane(isOpen: boolean): void {
  useEffect(() => {
    if (!isOpen) return
    open += 1
    return () => { open = Math.max(0, open - 1) }
  }, [isOpen])
}
