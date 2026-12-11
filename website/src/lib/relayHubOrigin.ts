/**
 * Where a RELAYED pane posts to its hub (RFC rfc-remote-crew-pane-relay): the
 * origin the hub's own model came from, recorded by `hostRelay.noteHostOrigin`,
 * or null before the hub has spoken. A direct pane's bridges read the hub from
 * `document.referrer`, but every relay response sends `Referrer-Policy:
 * no-referrer`, and the hub is not on loopback there, so each pane-to-host bridge
 * asks this first in a relayed pane.
 *
 * A leaf module (it imports only `basePath`) so store modules can read it without
 * pulling `hostRelay`'s graph into an import cycle.
 */
import { isRelayedPane } from './basePath'

let hubOrigin: string | null = null

/** Record the hub's origin; `hostRelay.noteHostOrigin` is the one writer. */
export function setRelayHubOrigin(origin: string | null): void {
  hubOrigin = origin
}

/** The hub origin for a relayed pane, or null (a direct pane, or none yet). */
export function relayedHostOrigin(): string | null {
  return isRelayedPane() ? hubOrigin : null
}
