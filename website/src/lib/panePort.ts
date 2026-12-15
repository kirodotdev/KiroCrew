/**
 * The MessagePort between the host page and one pane (RFC rfc-remote-crew-pane-relay,
 * §6.4, Phase 3).
 *
 * A relayed pane runs in an opaque sandbox, so its `postMessage` origin is the string
 * `"null"` and the host can only tell panes apart by `event.source`. The pane therefore
 * starts the handshake on every load, and the host answers only a window it mounted
 * itself, with one port per pane. A pane that reloads says hello again and gets a fresh
 * port, and the old one is closed.
 *
 * `postMessage` stays as the fallback for a pane that never opens a port (an old remote).
 * Everything sent over a port is treated as readable by a hostile pane, as it is today.
 */

import { registerModuleStateReset } from './moduleStateReset'

export const PANE_PORT_HELLO_TYPE = 'mc-pane-port-hello'
export const PANE_PORT_GRANT_TYPE = 'mc-pane-port'
export const PANE_PORT_VERSION = 1

function isEnvelope(data: unknown, type: string): boolean {
  if (!data || typeof data !== 'object') return false
  const d = data as { type?: unknown; v?: unknown }
  return d.type === type && d.v === PANE_PORT_VERSION
}

export const isPanePortHello = (data: unknown): boolean => isEnvelope(data, PANE_PORT_HELLO_TYPE)
export const isPanePortGrant = (data: unknown): boolean => isEnvelope(data, PANE_PORT_GRANT_TYPE)

/** Host side: the one open port of each pane, by pane id. */
export class PanePorts {
  private readonly ports = new Map<string, MessagePort>()

  /**
   * Hand `frame` a fresh port at `targetOrigin` and route what comes back to
   * `onMessage`. The caller has already matched `frame` to the sender of the hello,
   * and passes the hello's own origin, or `*` for a relayed pane, whose opaque
   * origin cannot be named. A document that took the frame's place since the hello
   * then gets no port unless it is a relayed pane's.
   */
  grant(id: string, frame: Window, targetOrigin: string, onMessage: (data: unknown) => void): void {
    this.close(id)
    const channel = new MessageChannel()
    channel.port1.onmessage = ev => {
      if (ev.data && typeof ev.data === 'object') onMessage(ev.data)
    }
    this.ports.set(id, channel.port1)
    // nosemgrep: javascript.browser.security.wildcard-postmessage-configuration.wildcard-postmessage-configuration
    frame.postMessage({ type: PANE_PORT_GRANT_TYPE, v: PANE_PORT_VERSION }, targetOrigin, [channel.port2])
  }

  /** Send over the pane's port, or by `postMessage` to `origin` when it has none. */
  send(id: string, frame: Window, message: unknown, origin: string): void {
    const port = this.ports.get(id)
    if (port) port.postMessage(message)
    else frame.postMessage(message, origin)
  }

  close(id: string): void {
    this.ports.get(id)?.close()
    this.ports.delete(id)
  }

  /** Close every port whose pane is not kept. */
  closeExcept(keep: (id: string) => boolean): void {
    for (const id of [...this.ports.keys()]) if (!keep(id)) this.close(id)
  }

  closeAll(): void {
    this.closeExcept(() => false)
  }
}

let parentPort: MessagePort | null = null
let hubOrigin = ''
const listening = new WeakSet<Window>()

/** Marks the `message` events the pane makes from its port, so a receiver can tell them from a window's. */
export const PANE_PORT_EVENT_ID = 'mc-pane-port'
export const isPortEvent = (e: MessageEvent): boolean => e.lastEventId === PANE_PORT_EVENT_ID

/**
 * Pane side: ask the host for a port. Does nothing in a top-level page. Call it
 * whenever a model arrives by window `postMessage` (that is how a pane learns the
 * host's origin, and how a reloaded document is re-bootstrapped), so each document
 * ends with the port the host holds. Only a grant from the parent window is taken,
 * and the newest one replaces the pane's port.
 *
 * A message over a port has no origin of its own, so each one is handed to the
 * pane's listeners as a `message` event from the parent window at `hostOrigin`,
 * the origin the first model came from. Those listeners already check
 * `event.source` and `event.origin`, so nothing downstream learns of the port.
 */
export function connectParentPort(hostOrigin: string, win: Window = window): void {
  const parent = win.parent
  if (!parent || parent === win) return
  hubOrigin = hostOrigin
  if (!listening.has(win)) {
    listening.add(win)
    win.addEventListener('message', (e: MessageEvent) => {
      if (e.source !== win.parent || !isPanePortGrant(e.data) || !e.ports[0]) return
      // The newest grant wins: the host closed the port it replaced.
      parentPort?.close()
      const port = e.ports[0]
      port.onmessage = ev =>
        win.dispatchEvent(
          new MessageEvent('message', {
            data: ev.data,
            origin: hubOrigin,
            source: win.parent,
            lastEventId: PANE_PORT_EVENT_ID,
          }),
        )
      parentPort = port
    })
  }
  parent.postMessage({ type: PANE_PORT_HELLO_TYPE, v: PANE_PORT_VERSION }, hostOrigin)
}

/** Pane side: send to the host over the port when there is one, else by `postMessage`. */
export function postToParent(message: unknown, targetOrigin: string, win: Window = window): void {
  if (parentPort) parentPort.postMessage(message)
  else win.parent?.postMessage(message, targetOrigin)
}

/** Test seam: no port and no host origin, as at load. */
export function __resetParentPortForTests(): void {
  parentPort?.close()
  parentPort = null
  hubOrigin = ''
}
registerModuleStateReset(__resetParentPortForTests)
