import { useEffect, type MutableRefObject } from 'react'
import { RELAY_PANE_OVERLAY_SELECTOR } from '../lib/relayCrewPanes'

/** A menu or dialog on screen over the panes. While a pane is in front the local pane (App's
 *  `data-local-pane`) and its overlay root (components/overlayRoot) are hidden, so the layers
 *  inside them, portalled or drawn in place, do not count. */
const hostOverlayUp = () =>
  Array.from(document.querySelectorAll(RELAY_PANE_OVERLAY_SELECTOR)).some(el => !el.closest('[data-local-pane], [data-local-overlay-root]'))

/**
 * The pane in front takes the keyboard, as a relay pane does (electron/relay-crew-window.js): focusing its frame
 * gives the pane back its own last focus. `shown`: the active pane is ready and no panel or card covers it. A pane
 * takes the keyboard once shown, while the window is active and no host menu or dialog is up; otherwise once the
 * window comes back or that layer closes, so typing in a dialog stays there. A pane that goes behind, or under a
 * panel, lets it go.
 */
export function useFrontPaneKeyboard(frames: MutableRefObject<Map<string, HTMLIFrameElement>>, activeId: string | null, shown: boolean) {
  useEffect(() => {
    for (const [id, el] of frames.current) if ((id !== activeId || !shown) && el === document.activeElement) el.blur()
    const el = activeId && shown ? frames.current.get(activeId) : undefined
    if (!el) return
    const take = () => {
      if (!document.hasFocus() || hostOverlayUp()) return false
      el.focus()
      return true
    }
    if (take()) return
    const retry = () => { if (take()) stop() }
    const mo = new MutationObserver(retry)
    const stop = () => {
      mo.disconnect()
      window.removeEventListener('focus', retry)
    }
    mo.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['role', 'data-native-overlay', 'data-relay-pane-overlay'] })
    window.addEventListener('focus', retry)
    return stop
  }, [frames, activeId, shown])
}
