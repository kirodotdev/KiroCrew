import { describe, expect, it, vi } from 'vitest'

import {
  PANE_PORT_GRANT_TYPE,
  PANE_PORT_HELLO_TYPE,
  PanePorts,
  connectParentPort,
  isPanePortGrant,
  isPanePortHello,
  isPortEvent,
  postToParent,
} from '../lib/panePort'

/** Whether `send` goes over the pane's port: true when nothing is posted to its window. */
function viaPort(ports: PanePorts, id: string): boolean {
  const frame = { postMessage: vi.fn() } as unknown as Window
  ports.send(id, frame, {}, 'https://pane.example')
  return (frame.postMessage as ReturnType<typeof vi.fn>).mock.calls.length === 0
}

function fakePort() {
  return { postMessage: vi.fn(), close: vi.fn(), onmessage: null } as unknown as MessagePort
}

describe('the pane port envelopes', () => {
  it('accepts only the exact type and version', () => {
    expect(isPanePortHello({ type: PANE_PORT_HELLO_TYPE, v: 1 })).toBe(true)
    expect(isPanePortHello({ type: PANE_PORT_HELLO_TYPE, v: 2 })).toBe(false)
    expect(isPanePortHello({ type: PANE_PORT_GRANT_TYPE, v: 1 })).toBe(false)
    expect(isPanePortGrant({ type: PANE_PORT_GRANT_TYPE, v: 1 })).toBe(true)
    expect(isPanePortGrant(null)).toBe(false)
    expect(isPanePortGrant('mc-pane-port')).toBe(false)
  })
})

describe('the host side', () => {
  it('grants a port at the origin it is given, routes what the pane sends, and replaces it on a new grant', async () => {
    const frame = { postMessage: vi.fn() } as unknown as Window
    const got: unknown[] = []
    const ports = new PanePorts()
    ports.grant('a', frame, 'http://127.0.0.1:7778', data => got.push(data))
    const [msg, target, transfer] = (frame.postMessage as ReturnType<typeof vi.fn>).mock.calls[0]
    expect(msg).toEqual({ type: PANE_PORT_GRANT_TYPE, v: 1 })
    expect(target).toBe('http://127.0.0.1:7778')
    expect(transfer).toHaveLength(1)
    expect(viaPort(ports, 'a')).toBe(true)

    // The pane's end of the channel talks to the host's end.
    const paneEnd = transfer[0] as MessagePort
    const arrived = new Promise<unknown>(resolve => ports.grant('a', frame, '*', resolve))
    const second = (frame.postMessage as ReturnType<typeof vi.fn>).mock.calls[1][2][0] as MessagePort
    second.postMessage({ hello: 1 })
    await expect(arrived).resolves.toEqual({ hello: 1 })
    expect(got).toEqual([])
    expect(paneEnd).toBeDefined()
    ports.closeAll()
    expect(viaPort(ports, 'a')).toBe(false)
  })

  it('sends over the port when there is one and by postMessage when there is not', () => {
    const frame = { postMessage: vi.fn() } as unknown as Window
    const ports = new PanePorts()
    ports.send('a', frame, { n: 1 }, 'https://pane.example')
    expect(frame.postMessage).toHaveBeenCalledWith({ n: 1 }, 'https://pane.example')
    ports.grant('a', frame, '*', () => undefined)
    ;(frame.postMessage as ReturnType<typeof vi.fn>).mockClear()
    ports.send('a', frame, { n: 2 }, 'https://pane.example')
    expect(frame.postMessage).not.toHaveBeenCalled()
  })

  it('closes every pane that is no longer kept', () => {
    const frame = { postMessage: vi.fn() } as unknown as Window
    const ports = new PanePorts()
    ports.grant('a', frame, '*', () => undefined)
    ports.grant('b', frame, '*', () => undefined)
    ports.closeExcept(id => id === 'a')
    expect(viaPort(ports, 'a')).toBe(true)
    expect(viaPort(ports, 'b')).toBe(false)
    ports.closeAll()
  })
})

describe('the pane side', () => {
  function paneWindow() {
    const parent = { postMessage: vi.fn() }
    const listeners: Array<(e: MessageEvent) => void> = []
    const win = {
      parent,
      addEventListener: (_t: string, fn: (e: MessageEvent) => void) => listeners.push(fn),
      removeEventListener: (_t: string, fn: (e: MessageEvent) => void) => {
        const i = listeners.indexOf(fn)
        if (i >= 0) listeners.splice(i, 1)
      },
    } as unknown as Window
    return { win, parent, listeners }
  }

  it('says hello to its parent and does nothing in a top-level page', () => {
    const { win, parent } = paneWindow()
    connectParentPort('https://hub.example', win)
    expect(parent.postMessage).toHaveBeenCalledWith({ type: PANE_PORT_HELLO_TYPE, v: 1 }, 'https://hub.example')
    const top = { addEventListener: vi.fn() } as unknown as Window & { parent: Window }
    top.parent = top
    connectParentPort('https://hub.example', top)
    expect(top.addEventListener).not.toHaveBeenCalled()
  })

  it('takes a port only from its parent, and then sends over it', () => {
    const { win, parent, listeners } = paneWindow()
    connectParentPort('https://hub.example', win)
    const port = fakePort()
    const grant = { type: PANE_PORT_GRANT_TYPE, v: 1 }
    listeners[0]({ source: {}, data: grant, ports: [port] } as unknown as MessageEvent)
    postToParent({ a: 1 }, 'https://hub.example', win)
    expect(port.postMessage).not.toHaveBeenCalled()
    expect(parent.postMessage).toHaveBeenLastCalledWith({ a: 1 }, 'https://hub.example')

    listeners[0]({ source: parent, data: grant, ports: [port] } as unknown as MessageEvent)
    postToParent({ a: 2 }, 'https://hub.example', win)
    expect(port.postMessage).toHaveBeenCalledWith({ a: 2 })
  })

  it('asks again for each model that comes by window and keeps the newest port', () => {
    const { win, parent, listeners } = paneWindow()
    connectParentPort('https://hub.example', win)
    connectParentPort('https://hub.example', win)
    expect(listeners).toHaveLength(1)
    expect(parent.postMessage).toHaveBeenCalledTimes(2)
    const first = fakePort()
    const second = fakePort()
    const grant = { type: PANE_PORT_GRANT_TYPE, v: 1 }
    listeners[0]({ source: parent, data: grant, ports: [first] } as unknown as MessageEvent)
    listeners[0]({ source: parent, data: grant, ports: [second] } as unknown as MessageEvent)
    expect(first.close).toHaveBeenCalled()
    postToParent({ a: 3 }, 'https://hub.example', win)
    expect(second.postMessage).toHaveBeenCalledWith({ a: 3 })
    expect(first.postMessage).not.toHaveBeenCalled()
  })

  it('hands what the host sends over the port to its listeners as a message from the host', () => {
    const { win, parent, listeners } = paneWindow()
    const seen: MessageEvent[] = []
    ;(win as unknown as { dispatchEvent: (e: Event) => boolean }).dispatchEvent = (e: Event) => {
      seen.push(e as MessageEvent)
      return true
    }
    connectParentPort('https://hub.example', win)
    const port = fakePort()
    listeners[0]({ source: parent, data: { type: PANE_PORT_GRANT_TYPE, v: 1 }, ports: [port] } as unknown as MessageEvent)
    ;(port.onmessage as (ev: MessageEvent) => void)({ data: { type: 'model' } } as MessageEvent)
    expect(seen).toHaveLength(1)
    expect(seen[0].data).toEqual({ type: 'model' })
    expect(seen[0].origin).toBe('https://hub.example')
    expect(seen[0].source).toBe(parent)
    expect(isPortEvent(seen[0])).toBe(true)
    expect(isPortEvent(new MessageEvent('message', { data: 1 }))).toBe(false)
  })
})
