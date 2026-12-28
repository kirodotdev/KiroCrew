/**
 * openMintedPopout: the shared open of both widget pop-outs (chat's "Open in new
 * tab", Mochi's "Open in browser"). The window opens inside the call, before the
 * mint, so an engine that drops the click's activation across a round trip
 * still opens it. The tab's frame loader then says it is ready, and is answered
 * with the minted URL by message (lib/popoutFrameLoader.js covers the tab side).
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

import { api } from '../api/client'
import { openMintedPopout } from '../lib/widgetPopoutWindow'

const BLOB = 'blob:http://localhost:6776/popout'
const WRAPPER = '<!DOCTYPE html><html><body><iframe sandbox="allow-scripts" data-popout-frame=""></iframe></body></html>'

/** A tab as `window.open` hands it back; *ready()* is its frame loader's message. */
function fakeTab() {
  const tab = {
    closed: false,
    postMessage: vi.fn(),
    close: vi.fn(() => { tab.closed = true }),
    ready(source: unknown = tab) {
      window.dispatchEvent(new MessageEvent('message', { source: source as Window, data: { type: 'kirocrew-popout:ready' } }))
    },
  }
  return tab
}

beforeEach(() => {
  vi.spyOn(URL, 'createObjectURL').mockReturnValue(BLOB)
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('openMintedPopout', () => {
  it('opens the tab before the mint, then hands the ready tab the minted URL', async () => {
    const tab = fakeTab()
    const order: string[] = []
    vi.spyOn(window, 'open').mockImplementation(() => { order.push('open'); return tab as unknown as Window })
    vi.spyOn(api, 'sandboxDocUrl').mockImplementation(async () => { order.push('mint'); return { url: '/sandbox-doc/d/tok' } })

    const done = openMintedPopout(WRAPPER, '<p>w</p>')
    // Synchronous in the call: the click's activation is still live here.
    expect(window.open).toHaveBeenCalledWith(BLOB, '_blank')
    tab.ready()
    expect(await done).toBe('opened')
    expect(order).toEqual(['open', 'mint'])
    expect(tab.postMessage).toHaveBeenCalledWith(
      { type: 'kirocrew-popout:frame', url: `${window.location.origin}/sandbox-doc/d/tok` },
      window.location.origin,
    )
  })

  it('answers only the window it opened', async () => {
    vi.useFakeTimers()
    const tab = fakeTab()
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/d/tok' })
    const done = openMintedPopout(WRAPPER, '<p>w</p>')
    tab.ready({})
    await vi.advanceTimersByTimeAsync(10_000)
    expect(await done).toBe('failed')
    expect(tab.postMessage).not.toHaveBeenCalled()
    expect(tab.close).toHaveBeenCalled()
  })

  it('mints nothing for a refused window', async () => {
    vi.spyOn(window, 'open').mockReturnValue(null)
    const mint = vi.spyOn(api, 'sandboxDocUrl')
    expect(await openMintedPopout(WRAPPER, '<p>w</p>')).toBe('blocked')
    expect(mint).not.toHaveBeenCalled()
  })

  it('closes the tab it opened when the mint is refused', async () => {
    const tab = fakeTab()
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    vi.spyOn(api, 'sandboxDocUrl').mockRejectedValueOnce(new Error('503'))
    const done = openMintedPopout(WRAPPER, '<p>w</p>')
    tab.ready()
    expect(await done).toBe('failed')
    expect(tab.close).toHaveBeenCalled()
    expect(tab.postMessage).not.toHaveBeenCalled()
  })

  it('in a relayed pane, mints without the pane base and sends the URL under it', async () => {
    const base = '/instance-pane/cap123'
    const tab = fakeTab()
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    const mint = vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/d/tok' })
    const done = openMintedPopout(WRAPPER, `<script src="${base}/vendor/tw.js"></script>`, { base })
    tab.ready()
    expect(await done).toBe('opened')
    // The live capability never reaches the model-written document.
    expect(mint).toHaveBeenCalledWith('<script src="/vendor/tw.js"></script>')
    expect(tab.postMessage.mock.calls[0][0]).toEqual({
      type: 'kirocrew-popout:frame',
      url: `${window.location.origin}${base}/sandbox-doc/d/tok`,
    })
  })

  it('names no origin when this document is opaque (a relayed pane), whose tab is opaque too', async () => {
    const tab = fakeTab()
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/d/tok' })
    vi.stubGlobal('origin', 'null')
    const done = openMintedPopout(WRAPPER, '<p>w</p>')
    tab.ready()
    expect(await done).toBe('opened')
    expect(tab.postMessage.mock.calls[0][1]).toBe('*')
  })

  it('tells nothing when the person closed the tab before it was ready', async () => {
    vi.useFakeTimers()
    const tab = fakeTab()
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/d/tok' })
    const done = openMintedPopout(WRAPPER, '<p>w</p>')
    tab.closed = true
    await vi.advanceTimersByTimeAsync(300)
    expect(await done).toBe('opened')
    expect(tab.close).not.toHaveBeenCalled()
  })
})
