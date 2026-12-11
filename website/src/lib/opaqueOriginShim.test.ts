/**
 * The opaque-origin stand-ins (RFC rfc-remote-crew-pane-relay). The window here
 * throws exactly where Chromium throws in an opaque origin (probed top level and
 * framed): every stand-in must turn that into a working, empty answer.
 */
import { describe, it, expect, vi } from 'vitest'

import { MemoryStorage, installOpaqueOriginShim, isOpaqueOrigin, makeRelayWorker, relayWorkerHref } from './opaqueOriginShim'

const denied = () => { throw new DOMException('sandboxed', 'SecurityError') }

class HttpRefusingWorker {
  static made: Array<[string, WorkerOptions | undefined]> = []
  constructor(url: string, options?: WorkerOptions) {
    // A relative URL resolves against the document's http base, so only an
    // opaque `data:` or `blob:` URL starts in an opaque origin.
    if (!/^(?:data|blob):/.test(String(url))) throw new DOMException('cross origin', 'SecurityError')
    HttpRefusingWorker.made.push([String(url), options])
  }
}

class RefusingChannel {
  constructor() { throw new DOMException('opaque', 'SecurityError') }
}

function opaqueWindow() {
  const win: Record<string, unknown> = {}
  for (const name of ['localStorage', 'sessionStorage', 'caches']) {
    Object.defineProperty(win, name, { get: denied, configurable: true })
  }
  win.indexedDB = { open: denied, deleteDatabase: denied }
  const navigator: Record<string, unknown> = { locks: { request: denied }, storage: { estimate: denied } }
  Object.defineProperty(navigator, 'serviceWorker', { get: denied, configurable: true })
  win.navigator = navigator
  const document: Record<string, unknown> = { baseURI: 'https://hub.example/instance-pane/CAP/' }
  Object.defineProperty(document, 'cookie', { get: denied, set: denied, configurable: true })
  win.document = document
  win.Worker = HttpRefusingWorker
  win.BroadcastChannel = RefusingChannel
  return win as unknown as Window & typeof globalThis
}

describe('opaqueOriginShim', () => {
  it('activates only in an opaque origin', () => {
    expect(isOpaqueOrigin({ origin: 'null' })).toBe(true)
    expect(isOpaqueOrigin({ origin: 'https://hub.example' })).toBe(false)
  })

  it('gives each storage an in-memory Storage', () => {
    const win = opaqueWindow()
    const installed = installOpaqueOriginShim(win)
    expect(installed).toEqual(expect.arrayContaining(['localStorage', 'sessionStorage']))
    win.localStorage.setItem('k', 'v')
    expect(win.localStorage.getItem('k')).toBe('v')
    expect(win.sessionStorage.getItem('k')).toBeNull()
    expect(win.localStorage.length).toBe(1)
    win.localStorage.clear()
    expect(win.localStorage.key(0)).toBeNull()
  })

  it('fails an IndexedDB open asynchronously instead of throwing', async () => {
    const win = opaqueWindow()
    installOpaqueOriginShim(win)
    const req = win.indexedDB.open('db')
    const failed = await new Promise<string>(resolve => { req.onerror = () => resolve((req.error as DOMException).name) })
    expect(failed).toBe('SecurityError')
  })

  it('answers Cache Storage as empty', async () => {
    const win = opaqueWindow()
    installOpaqueOriginShim(win)
    await expect(win.caches.keys()).resolves.toEqual([])
    await expect(win.caches.has('x')).resolves.toBe(false)
    await expect(win.caches.open('x')).rejects.toThrow()
  })

  it('answers the service worker container with no worker', async () => {
    const win = opaqueWindow()
    installOpaqueOriginShim(win)
    expect(win.navigator.serviceWorker.controller).toBeNull()
    await expect(win.navigator.serviceWorker.getRegistrations()).resolves.toEqual([])
    await expect(win.navigator.serviceWorker.register('/sw.js')).rejects.toThrow()
  })

  it('starts an http worker through an opaque loader that loads the real script', () => {
    HttpRefusingWorker.made = []
    const win = opaqueWindow()
    installOpaqueOriginShim(win)
    new win.Worker('assets/diff.worker.js', { type: 'module' })
    new win.Worker('/instance-pane/CAP/assets/classic.js')
    const [module, classic] = HttpRefusingWorker.made
    expect(module[0]).toBe(
      'data:text/javascript,' + encodeURIComponent('import "https://hub.example/instance-pane/CAP/assets/diff.worker.js"'),
    )
    expect(module[1]).toEqual({ type: 'module' })
    expect(classic[0]).toMatch(/^blob:/)
  })

  it('rebases a root-absolute worker URL under the capability prefix', () => {
    // The build emits `/assets/x.worker.js`; in a relayed pane that is the hub's
    // own path, which serves no CORS-approved script to the opaque worker.
    HttpRefusingWorker.made = []
    const win = opaqueWindow()
    installOpaqueOriginShim(win)
    new win.Worker('/assets/diff.worker.js?v=1', { type: 'module' })
    expect(HttpRefusingWorker.made[0][0]).toBe(
      'data:text/javascript,' + encodeURIComponent('import "https://hub.example/instance-pane/CAP/assets/diff.worker.js?v=1"'),
    )
  })

  it.each([
    ['/assets/a.js', 'https://hub.example/instance-pane/CAP/assets/a.js'],
    ['/instance-pane/CAP/assets/a.js', 'https://hub.example/instance-pane/CAP/assets/a.js'],
    ['assets/a.js', 'https://hub.example/instance-pane/CAP/assets/a.js'],
    ['https://cdn.example/w.js', 'https://cdn.example/w.js'],
  ])('keeps worker %s under the prefix as %s', (raw, href) => {
    expect(relayWorkerHref(raw, 'https://hub.example/instance-pane/CAP/')).toBe(href)
  })

  it('keeps a worker under the hub proxy mount and capability prefix', () => {
    expect(relayWorkerHref('/assets/w.js', 'https://hub.example/proxy/kirocrew/instance-pane/CAP/chat'))
      .toBe('https://hub.example/proxy/kirocrew/instance-pane/CAP/assets/w.js')
  })

  it('leaves a worker URL alone outside a relayed pane', () => {
    expect(relayWorkerHref('/assets/a.js', 'https://hub.example/')).toBe('https://hub.example/assets/a.js')
  })

  it('leaves a worker the browser accepts alone', () => {
    HttpRefusingWorker.made = []
    const Relay = makeRelayWorker(HttpRefusingWorker as unknown as typeof Worker, 'https://hub.example/')
    new Relay('blob:null/abc')
    expect(HttpRefusingWorker.made).toEqual([['blob:null/abc', undefined]])
  })

  it('reads the cookie as empty and ignores writes', () => {
    const win = opaqueWindow()
    installOpaqueOriginShim(win)
    win.document.cookie = 'a=1'
    expect(win.document.cookie).toBe('')
  })

  it('grants a lock at once', async () => {
    const win = opaqueWindow()
    installOpaqueOriginShim(win)
    const held = vi.fn((lock: { name: string }) => lock.name)
    await expect(win.navigator.locks.request('x', held)).resolves.toBe('x')
    await expect(win.navigator.locks.request('y', { mode: 'shared' }, held)).resolves.toBe('y')
  })

  it('estimates no storage and never persists', async () => {
    const win = opaqueWindow()
    installOpaqueOriginShim(win)
    await expect(win.navigator.storage.estimate()).resolves.toEqual({ usage: 0, quota: 0 })
    await expect(win.navigator.storage.persisted()).resolves.toBe(false)
  })

  it('gives a refused BroadcastChannel a channel that delivers nothing', () => {
    const win = opaqueWindow()
    installOpaqueOriginShim(win)
    const channel = new win.BroadcastChannel('x')
    expect(channel.name).toBe('x')
    expect(() => channel.postMessage('hi')).not.toThrow()
    expect(() => channel.close()).not.toThrow()
  })

  it('keeps a MemoryStorage per instance', () => {
    const a = new MemoryStorage()
    const b = new MemoryStorage()
    a.setItem('k', '1')
    expect(b.getItem('k')).toBeNull()
  })
})
