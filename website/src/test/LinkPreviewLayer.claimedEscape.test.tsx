import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { createElement } from 'react'
import { render, waitFor, act, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { READY_TIMEOUT_MS } from '../linkPreview/linkPreviewFrames'
import { fromFrame, installFrameWindows, sentTo } from './LinkPreviewFramesTestUtils'

// An Escape another owner already claimed (defaultPrevented: the message box
// closing the chat side panel) leaves the link card and its failure card open;
// the next, unclaimed Escape closes them.

const listApps = vi.fn()
vi.mock('../api/client', () => ({ api: { listApps: () => listApps() } }))

const APP = {
  name: 'cards-app',
  enabled: true,
  manifest: { contributes: { linkPreviews: [{ id: 'cards', entry: 'dist/lp.mjs', hosts: ['tickets.example.com'] }] } },
}
const mint = vi.fn(async () => ({ frame: '/app-frame/cards-app/lp/f/tok', capability: 'cap-1', ttl: 3600 }))
installFrameWindows()

function theFrame() {
  const el = document.querySelector<HTMLIFrameElement>('iframe[data-link-preview-frame]')
  if (!el) throw new Error('no frame')
  return el
}

async function mount() {
  const mod = await import('../linkPreview/LinkPreviewLayer')
  mod.setLinkPreviewMintForTest(mint)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(createElement(QueryClientProvider, { client: qc }, createElement(mod.default)))
  await waitFor(() => expect(listApps).toHaveBeenCalled())
  await act(async () => { await vi.advanceTimersByTimeAsync(50) })
}

function link() {
  const a = document.createElement('a')
  a.href = 'https://tickets.example.com/t/TK-1'
  a.textContent = 'TK-1'
  a.getBoundingClientRect = () => ({ left: 100, top: 50, width: 40, height: 16, right: 140, bottom: 66, x: 100, y: 50, toJSON() {} })
  const holder = document.createElement('div')
  holder.setAttribute('data-link-preview-scope', '')
  holder.append(a)
  document.body.append(holder)
  return a
}

/** An Escape that a window-capture owner claimed before the layer saw it. */
function claimedEscape(target: EventTarget = document) {
  const claim = (e: KeyboardEvent) => e.preventDefault()
  window.addEventListener('keydown', claim, true)
  try { fireEvent.keyDown(target, { key: 'Escape' }) } finally { window.removeEventListener('keydown', claim, true) }
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  listApps.mockResolvedValue([APP])
})
afterEach(async () => {
  const mod = await import('../linkPreview/LinkPreviewLayer')
  mod.setLinkPreviewMintForTest()
  listApps.mockReset()
  mint.mockClear()
  document.body.replaceChildren()
  vi.useRealTimers()
})

describe('LinkPreviewLayer: a claimed Escape is not its own', () => {
  it('a showing card stays on a claimed Escape and hides on the next plain one', async () => {
    await mount()
    fireEvent.pointerOver(link())
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const el = theFrame()
    const sent = sentTo(el)
    fromFrame(el, 'ready')
    await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    expect(sent.at(-1)).toMatchObject({ type: 'show' })
    claimedEscape()
    expect(sent.some((m) => m.type === 'hide')).toBe(false)
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(sent.at(-1)).toMatchObject({ type: 'hide', reason: 'escape' })
  })

  it('the failure card stays on a claimed Escape and closes on the next plain one', async () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      await mount()
      fireEvent.pointerOver(link())
      await act(async () => { await vi.advanceTimersByTimeAsync(READY_TIMEOUT_MS + 10) })
      const failed = () => document.querySelector('[data-testid="link-preview-failed"]')
      expect(failed()).not.toBeNull()
      claimedEscape()
      expect(failed()).not.toBeNull()
      fireEvent.keyDown(document, { key: 'Escape' })
      expect(failed()).toBeNull()
    } finally {
      errors.mockRestore()
    }
  })
})
