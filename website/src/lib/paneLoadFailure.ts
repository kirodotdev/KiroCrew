/**
 * Recover a remote-crew pane whose own document load failed (desktop app only).
 *
 * A pane that was ready can load a document the dashboard did not ask for: it
 * reloads itself after its gateway comes back on a new version or bundle
 * (hooks/websocket/bundleReload.ts) or after an update restart
 * (reconnectCatchUp.ts). If that load is refused or cannot connect, the frame
 * shows an error page, posts nothing and stays marked ready, so the load
 * watchdog never arms and neither the error panel nor Retry appears. The main
 * process sees the failure and relays it (electron/pane-load-failure.js).
 *
 * The answer is order-safe: an error page never posts `mc-embedded-ready`, so
 * retracting readiness on a FAILED load cannot erase a ready from the document
 * that replaced it (a plain iframe `load` event could). It then re-mints the
 * pane once, which reloads it through a fresh sign-in link; the watchdog, now
 * armed, shows the error panel if that load fails too. Only a ready pane
 * re-mints, so a pane that keeps failing does not loop.
 */
import { useEffect } from 'react'
import { useAppDispatch, useAppStore } from '../store'
import { clearPaneReady } from '../store/instancesSlice'
import { paneLog } from './paneLog'
import { resolveTunnelOrigin } from './tunnelOrigin'

export function useRecoverFailedPaneLoads(
  portToId: () => Map<number, string>,
  remint: (id: string) => Promise<void>,
): void {
  const store = useAppStore()
  const dispatch = useAppDispatch()
  useEffect(() => {
    const subscribe = window.electronAPI?.onPaneLoadFailed
    if (typeof subscribe !== 'function') return
    return subscribe(url => {
      let origin: string
      try {
        origin = new URL(url).origin
      } catch {
        return
      }
      const id = resolveTunnelOrigin(origin, portToId())
      if (!id) return
      const wasReady = !!store.getState().instances.ready?.[id]
      paneLog('load-failed', { id, wasReady })
      if (!wasReady) return
      dispatch(clearPaneReady(id))
      void remint(id)
    })
  }, [store, dispatch, portToId, remint])
}
