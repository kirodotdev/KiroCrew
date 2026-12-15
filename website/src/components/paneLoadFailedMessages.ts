/**
 * What the remote-crew viewport's load-timeout panel says when a pane never
 * announced readiness and the backend gave no error of its own. Split out of
 * InstancesViewport to keep it under the file-size cap.
 */
import { i18nT } from '../i18n/t'
import { sshForwardCommand } from '../utils/panePortProbe'
import type { RelayFront } from './useRelayFrontProbe'

// What the panel says when this browser cannot reach the pane's port. Worded as
// the likely cause next to the restart one, because a same-host forward whose
// far end is down fails the probe the same way. The command forwards every
// crew's pane port, so one paste fixes every pane.
export function panePortUnreachableMessage(port: number, forwardPorts: number[]): string {
  return i18nT('components.instancesViewport.pane_port_unreachable', {
    port,
    command: sshForwardCommand([...forwardPorts, port]),
  })
}

/**
 * What the panel says for a RELAYED pane. Behind a front that signs in every
 * request it is the non-loopback card's own text. Otherwise it is the usual
 * text plus one conditional line: the hub cannot tell a pane the front refused
 * from a remote that is restarting, so it never claims the pane's page loaded.
 */
export function relayPaneLoadFailedMessage(front: RelayFront): string {
  return i18nT(front === 'signs-in'
    ? 'components.instancesViewport.relay_front_signs_in'
    : 'components.instancesViewport.relay_pane_never_loaded')
}
