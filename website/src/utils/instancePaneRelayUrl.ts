/**
 * Where a remote crew's pane loads from: the loopback forward port, or -- when
 * the dashboard is reached over a non-loopback origin (an HTTPS tunnel) and the
 * pane relay is on -- the hub's own origin under `/instance-pane/<capability>/`.
 *
 * This is the HTTP pane relay of RFC `rfc-remote-crew-pane-relay`. It is NOT the
 * peer relay-client "Relay Crew Panes" (`lib/relayCrewPanes.ts`,
 * `lib/paneRelayCrews.ts`): those carry a crew reached through the Kiro relay, a
 * different subsystem that happens to share the word "relay". Nothing here touches
 * that one.
 *
 * Pure: the caller resolves the origin, the setting and (for the relay path) a
 * minted capability, and passes them in. The loopback branch returns exactly the
 * URL the pane has always loaded, so a loopback dashboard is byte-identical to
 * before this feature.
 */

import { PANE_SLOT_HINT_PARAM } from '../lib/paneLastSlot'
import { SAFE_RELOAD_PARAM } from '../lib/safeReload'

export interface PaneLoad {
  /** The loopback forward port the gateway holds for this crew. */
  port: number
  /** The dashboard token for the loopback pane (unused on the relay path -- the
   *  hub holds the remote session itself there). */
  token: string
  /** The pane slot hint, or '' for none. */
  slot?: string
  /** The host page is a safe reload: the pane loads safe too, so a startup module
   *  or remembered chat that froze it is not opened again. */
  safe?: boolean
}

export interface RelayPaneLoad {
  /** The minted pane-relay capability (a bearer secret, the first path segment). */
  capability: string
  /** The pane slot hint, or '' for none. */
  slot?: string
  /** As {@link PaneLoad.safe}. */
  safe?: boolean
}

function slotSuffix(slot: string | undefined, sep: '?' | '&'): string {
  return slot ? `${sep}${PANE_SLOT_HINT_PARAM}=${encodeURIComponent(slot)}` : ''
}

function safeSuffix(safe: boolean | undefined, sep: '?' | '&'): string {
  return safe ? `${sep}${SAFE_RELOAD_PARAM}=1` : ''
}

/**
 * The pane iframe `src` for the LOOPBACK path -- the gateway on the same machine
 * as the browser, reached at `http://<hostname>:<port>/`. Unchanged from before
 * the relay: same scheme, host, token query and slot hint.
 */
export function loopbackPaneUrl(hostname: string, load: PaneLoad): string {
  return (
    `http://${hostname}:${load.port}/?token=${encodeURIComponent(load.token)}`
    + slotSuffix(load.slot, '&')
    + safeSuffix(load.safe, '&')
  )
}

/**
 * The `sandbox` attribute of a relayed pane's frame: exactly the grants of the
 * relay's own CSP `sandbox` directive (`pane_csp`), never `allow-same-origin`.
 * The pane loads from the hub's own origin, so a response that lost its CSP
 * (a cached shell, an error page) must still not run on the hub origin.
 */
export const RELAY_PANE_SANDBOX = 'allow-scripts allow-forms allow-popups allow-modals allow-downloads'

/**
 * The pane iframe `src` for the RELAY path -- the hub's OWN origin, under the
 * capability prefix, as a root-relative URL so it inherits the dashboard's scheme
 * and host (the tunnel origin). No token: the hub holds the remote session itself.
 * The capability is path-segment-encoded so a `/` or `?` in it cannot split the
 * path (``token_urlsafe`` never emits those, but encoding is the safe contract).
 */
export function relayPaneUrl(load: RelayPaneLoad): string {
  const slot = slotSuffix(load.slot, '?')
  return `/instance-pane/${encodeURIComponent(load.capability)}/${slot}${safeSuffix(load.safe, slot ? '&' : '?')}`
}
