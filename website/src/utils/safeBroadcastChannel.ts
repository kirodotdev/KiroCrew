/**
 * Open a `BroadcastChannel`, or `null` where the platform has none or refuses one.
 *
 * Constructing a `BroadcastChannel` THROWS `SecurityError` in an opaque-origin
 * document: a relayed remote pane is served under a CSP `sandbox` with no
 * `allow-same-origin`, so its origin is opaque and storage-partitioned APIs are
 * unavailable. Every cross-window channel the dashboard opens goes through this
 * so that document degrades to "no sibling windows to sync with" instead of a
 * crashed subscription or a module that fails to evaluate.
 */
export function openBroadcastChannel(name: string): BroadcastChannel | null {
  if (typeof BroadcastChannel === 'undefined') return null
  try {
    return new BroadcastChannel(name)
  } catch {
    return null
  }
}
