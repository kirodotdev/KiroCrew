/**
 * Mochi WidgetFrame contract: the compositing promotion (#8037), the sandbox,
 * and how the frame gets its document.
 *
 * The dashboard's sandbox-doc frames were all promoted to their own compositing
 * layer (#7931) after an engine was measured laying a document out, running its
 * scripts and reporting a correct height while rasterizing nothing — a
 * correctly sized, visible frame painting an empty box, silent by construction.
 * Mochi's widget frame renders the same kind of model-authored document, so it
 * carries the same promotion.
 *
 * The document is minted to a /sandbox-doc/ URL, never set as srcdoc: a srcdoc
 * document inherits this window's script policy, which still allows inline
 * script, and a fetched one does not.
 *
 * A test DOM computes no layout and paints nothing, so dropping the property is
 * invisible to every other assertion in this suite: the style assertion below
 * is the whole guard.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'

import { WidgetFrame } from '../src/renderer/WidgetFrame'
import { api as mochiApi } from '../src/mochiApi'
import { api } from '../../../api/client'
import { FRAME_ALIVE_MESSAGE_TYPE, FRAME_PING_MESSAGE_TYPE } from '../../../lib/widgetSrcdoc'
import { FRAME_ALIVE_TIMEOUT_MS } from '../../../hooks/useFrameAliveRecovery'

let mints = 0
beforeEach(() => {
  mints = 0
  vi.spyOn(api, 'sandboxDocUrl')
  // Every test starts from this answer, so one a test sets does not reach the next.
  vi.mocked(api.sandboxDocUrl).mockImplementation(async () => ({ url: `/sandbox-doc/d${++mints}/tok` }))
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

/** The document the last mint received. */
function minted(): string {
  const calls = vi.mocked(api.sandboxDocUrl).mock.calls
  if (!calls.length) throw new Error('the widget frame never minted a document URL')
  return String(calls[calls.length - 1][0])
}

async function mountWidget(html: string, title = 'T') {
  const mounted = render(<WidgetFrame html={html} title={title} />)
  const iframe = await waitFor(() => {
    const el = mounted.container.querySelector('iframe')
    expect(el).not.toBeNull()
    return el as HTMLIFrameElement
  })
  return { ...mounted, iframe, doc: minted() }
}

/** A stand-in window for the frame: the test DOM gives a cross-origin frame none. */
function standIn(iframe: HTMLIFrameElement) {
  const win = { postMessage: vi.fn(), location: { replace: vi.fn() } }
  Object.defineProperty(iframe, 'contentWindow', { configurable: true, value: win })
  return win
}

function postFrom(source: unknown, data: unknown) {
  const ev = new MessageEvent('message', { data })
  Object.defineProperty(ev, 'source', { value: source })
  act(() => { window.dispatchEvent(ev) })
}

describe('mochi WidgetFrame paint contract', () => {
  it('gives the frame its own compositing layer so a skipped first paint cannot blank it', async () => {
    const { iframe } = await mountWidget('<p>promoted</p>')
    expect(iframe.style.transform).toBe('translateZ(0)')
  })

  it('keeps the promotion additive: the frame still fills its card and blocks out its height', async () => {
    // The transform must join the existing inline sizing, not replace it — a
    // frame that lost `display: block` or its width would change geometry for
    // every widget, which is a bigger regression than the one being fixed.
    const { iframe } = await mountWidget('<p>sized</p>')
    expect(iframe.style.display).toBe('block')
    expect(iframe.style.width).toBe('100%')
    // happy-dom serializes the `border` shorthand loosely, so match the style
    // rather than the exact serialized string.
    expect(iframe.style.borderStyle).toContain('none')
    // The frame is the bottom element of a rounded, clipping card, so its
    // bottom corners come from this wrapper. Promotion moves the frame onto
    // its own layer, and rounded-clipping a composited descendant is
    // compositor-side behaviour — pin the clip so the exposure stays guarded.
    const wrapper = iframe.parentElement as HTMLElement
    expect(wrapper.style.overflow).toBe('hidden')
  })

  it('keeps the frame sandboxed and its document built, not the raw model HTML', async () => {
    // The null-origin sandbox stays exactly allow-scripts, and the model HTML
    // reaches the frame only through buildSrcdoc's document (CSP'd wrapper),
    // never raw.
    const { iframe, doc } = await mountWidget('<p>handoff</p>')
    expect(iframe.getAttribute('sandbox')).toBe('allow-scripts')
    expect(doc).not.toBe('<p>handoff</p>')
    expect(doc).toContain('<p>handoff</p>')
    expect(doc).toContain('Content-Security-Policy')
  })

  it('does not delegate clipboard-write to agent-authored HTML', async () => {
    // A delegated write permission lets an on-load script overwrite the
    // clipboard without a Copy action. The injected shim still lets a real
    // button press fall back to execCommand without widening frame permissions.
    const { iframe } = await mountWidget('<p>allow</p>')
    expect(iframe.hasAttribute('allow')).toBe(false)
  })
})

describe('mochi WidgetFrame document', () => {
  it('loads the document from a minted /sandbox-doc/ URL, never as srcdoc', async () => {
    const { iframe } = await mountWidget('<p>served</p>')
    expect(iframe.hasAttribute('srcdoc')).toBe(false)
    expect(iframe.getAttribute('src')).toMatch(/\/sandbox-doc\/d1\/tok$/)
    expect(iframe.getAttribute('title')).toBe('T')
  })

  it('builds a document that reports its height and answers the host ping', async () => {
    const { doc } = await mountWidget('<p>x</p>')
    expect(doc).toContain('mc-widget-height')
    expect(doc).toContain(FRAME_PING_MESSAGE_TYPE)
  })

  it('holds the box and shows no frame while the URL is in flight', () => {
    vi.mocked(api.sandboxDocUrl).mockImplementation(() => new Promise(() => {}))
    const { container } = render(<WidgetFrame html="<p>slow</p>" title="T" />)
    expect(container.querySelector('iframe')).toBeNull()
    const box = container.querySelector('div[aria-hidden]') as HTMLElement
    expect(box.style.height).toBe('160px')
  })

  it('offers Retry on a refused mint, and Retry draws the widget', async () => {
    // The first mint is refused, the next one served.
    let refused = false
    vi.mocked(api.sandboxDocUrl).mockImplementation(async () => {
      if (!refused) { refused = true; throw new Error('403') }
      return { url: `/sandbox-doc/d${++mints}/tok` }
    })
    const { container } = render(<WidgetFrame html="<p>again</p>" title="T" />)
    const retry = await screen.findByRole('button', { name: 'Retry' })
    expect(screen.getByText("Couldn't render this widget")).toBeTruthy()
    expect(container.querySelector('iframe')).toBeNull()
    fireEvent.click(retry)
    const iframe = await waitFor(() => {
      const el = container.querySelector('iframe')
      expect(el).not.toBeNull()
      return el as HTMLIFrameElement
    })
    expect(iframe.getAttribute('src')).toMatch(/\/sandbox-doc\/d1\/tok$/)
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
    expect(api.sandboxDocUrl).toHaveBeenCalledTimes(2)
  })

  it('sizes itself from the height its own frame reports, within bounds', async () => {
    const { iframe } = await mountWidget('<p>tall</p>')
    const win = standIn(iframe)
    postFrom(win, { type: 'mc-widget-height', height: 320 })
    expect(iframe.style.height).toBe('320px')
    postFrom(win, { type: 'mc-widget-height', height: 99_999 })
    expect(iframe.style.height).toBe('600px')
    // Another window's report is ignored.
    postFrom({}, { type: 'mc-widget-height', height: 100 })
    expect(iframe.style.height).toBe('600px')
  })

  it('replaces the document in place when the widget changes', async () => {
    const { iframe, rerender } = await mountWidget('<p>one</p>')
    const win = standIn(iframe)
    rerender(<WidgetFrame html="<p>two</p>" title="T" />)
    await waitFor(() => expect(win.location.replace).toHaveBeenCalledWith('/sandbox-doc/d2/tok'))
    expect(minted()).toContain('<p>two</p>')
    // The attribute keeps the first url, so no history entry is recorded.
    expect(iframe.getAttribute('src')).toMatch(/\/sandbox-doc\/d1\/tok$/)
  })

  // A frame the browser reloads by itself finds its single-use url spent: the host
  // pings it on each `load`, a 404 cannot answer, and no answer mints a new url
  // (hooks/useFrameAliveRecovery.ts).
  async function reloadOntoSpentUrl(answer: boolean) {
    const { iframe } = await mountWidget('<p>reloaded</p>')
    const win = standIn(iframe)
    // Attach the recovery's load listener before the fake clock is installed.
    await act(async () => {})
    vi.useFakeTimers()
    try {
      act(() => { fireEvent.load(iframe) })
      expect(win.postMessage).toHaveBeenCalledWith({ type: FRAME_PING_MESSAGE_TYPE }, '*')
      if (answer) postFrom(win, { type: FRAME_ALIVE_MESSAGE_TYPE })
      act(() => { vi.advanceTimersByTime(FRAME_ALIVE_TIMEOUT_MS) })
    } finally {
      vi.useRealTimers()
    }
    await act(async () => {})
  }

  it('mints a new url when a reload onto the spent url goes unanswered', async () => {
    await reloadOntoSpentUrl(false)
    expect(api.sandboxDocUrl).toHaveBeenCalledTimes(2)
  })

  it('leaves a reloaded document that answers alone', async () => {
    await reloadOntoSpentUrl(true)
    expect(api.sandboxDocUrl).toHaveBeenCalledTimes(1)
  })

  it('pops out the same built document', async () => {
    const open = vi.spyOn(mochiApi, 'openWidgetExternal').mockImplementation(() => {})
    const { doc } = await mountWidget('<p>pop</p>', 'Chart')
    fireEvent.click(screen.getByRole('button', { name: 'Open in browser' }))
    expect(open).toHaveBeenCalledWith(doc, 'Chart')
  })
})
