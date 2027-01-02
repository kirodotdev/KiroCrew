/**
 * `isWindowAway()` as React state, for what should rest while nobody uses this window.
 *
 * An embedded pane never counts as away: its document has no focus while another part of
 * the same window has it, and it cannot tell that from the person having left.
 */
import { useSyncExternalStore } from 'react'
import { isEmbeddedPane } from '../lib/embedded'
import { isWindowAway } from './windowAway'

function subscribe(changed: () => void): () => void {
  window.addEventListener('focus', changed)
  window.addEventListener('blur', changed)
  document.addEventListener('visibilitychange', changed)
  return () => {
    window.removeEventListener('focus', changed)
    window.removeEventListener('blur', changed)
    document.removeEventListener('visibilitychange', changed)
  }
}

export function useWindowAway(): boolean {
  return useSyncExternalStore(subscribe, () => !isEmbeddedPane() && isWindowAway())
}
