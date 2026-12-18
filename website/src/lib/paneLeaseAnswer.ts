/**
 * The pane half of the parent's ready lease (components/usePaneLease.ts):
 * answer `mc-embedded-ping {nonce}` from the direct parent with
 * `mc-embedded-alive {nonce}`.
 *
 * Installed once from main.tsx, not from a component, so it answers for the
 * whole document lifetime: the React tree can unmount EmbeddedHostBridge for a
 * while (a gate screen) on a live document, and a component listener would let
 * the parent revoke a pane that is not blank. Synchronous on purpose: a hidden
 * pane may get no animation frames, and the answer proves the script runs, not
 * that the pane paints.
 */
export function installPaneLeaseAnswer(): () => void {
  const onMessage = (e: MessageEvent) => {
    if (e.source !== window.parent) return
    const msg = e.data as { type?: unknown; nonce?: unknown } | null
    if (msg?.type !== 'mc-embedded-ping' || typeof msg.nonce !== 'string' || msg.nonce.length > 64) return
    window.parent.postMessage({ type: 'mc-embedded-alive', v: 1, nonce: msg.nonce }, e.origin)
  }
  window.addEventListener('message', onMessage)
  return () => window.removeEventListener('message', onMessage)
}
