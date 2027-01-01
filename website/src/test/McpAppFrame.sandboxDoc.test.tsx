/**
 * An MCP App document is stashed and loaded by its /sandbox-doc/ URL in every
 * pane, never inline from `srcdoc`: an inline document would inherit the
 * dashboard's own script policy, and in a relayed remote pane the pane's URL,
 * which carries its bearer capability. No frame mounts until that URL lands.
 * The URL is single-use, so a frame the browser reloads onto it is remounted
 * with a fresh one when its document stops answering the alive ping.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import McpAppFrame from '../components/McpAppFrame'
import type { McpAppRenderPayload } from '../lib/mcpAppSrcdoc'
import { i18nT } from '../i18n/t'
import { FRAME_ALIVE_MESSAGE_TYPE, FRAME_PING_MESSAGE_TYPE } from '../lib/widgetSrcdoc'
import { FRAME_ALIVE_MAX_RECOVERIES, FRAME_ALIVE_TIMEOUT_MS } from '../hooks/useFrameAliveRecovery'

const sandbox = vi.hoisted(() => ({
  url: null as string | null,
  failed: false,
  stalled: false,
  retry: vi.fn(),
  docs: [] as Array<string | null>,
  policies: [] as unknown[],
  /** Hook instances created: each one is a fresh mint. */
  mints: 0,
}))

vi.mock('../hooks/useSandboxDoc', async () => {
  const { useRef } = await import('react')
  return {
    useSandboxDoc: (srcdoc: string | null, policy?: unknown) => {
      const instance = useRef(0)
      if (!instance.current) instance.current = ++sandbox.mints
      sandbox.docs.push(srcdoc)
      sandbox.policies.push(policy)
      return {
        url: srcdoc ? sandbox.url : null,
        failed: sandbox.failed,
        pending: false,
        stalled: sandbox.stalled,
        retry: sandbox.retry,
      }
    },
  }
})

// The notice sits behind a React.lazy boundary (McpAppLoadNotice); a cold
// import under a loaded runner can take longer than the default 1 s wait.
const LAZY_WAIT = { timeout: 5000 }

const payload: McpAppRenderPayload = {
  session_key: 'slot-1',
  tool_call_id: 'call-1',
  server: 'srv',
  tool: 'tool',
  html: '<!doctype html><html><head></head><body>app</body></html>',
  csp: null,
  permissions: null,
  spool_id: 'uuid-1',
}

describe('McpAppFrame loads its app from a sandbox-doc URL', () => {
  beforeEach(() => {
    sandbox.failed = false
    sandbox.stalled = false
    sandbox.retry.mockClear()
    sandbox.docs = []
    sandbox.mints = 0
  })

  it('stashes the built app document, its bridge guard first and no policy of its own', () => {
    sandbox.url = null
    renderWithProviders(<McpAppFrame payload={payload} />)
    const doc = sandbox.docs.at(-1) ?? ''
    expect(doc.startsWith('<!doctype html><script>')).toBe(true)
    expect(doc).not.toContain('Content-Security-Policy')
    expect(doc).toContain('<body>app</body>')
  })

  it('mounts no frame until the stashed document URL lands, and holds its box', () => {
    sandbox.url = null
    const { container } = renderWithProviders(<McpAppFrame payload={payload} />)
    expect(container.querySelector('iframe')).toBeNull()
    // The row keeps the frame's height, so it does not jump when the app arrives.
    expect(container.querySelector<HTMLElement>('div[aria-hidden="true"]')?.style.height).toBe('480px')
  })

  it('loads the app by URL, never inline', () => {
    sandbox.url = '/sandbox-doc/d1/t1'
    const { container } = renderWithProviders(<McpAppFrame payload={payload} />)
    const iframe = container.querySelector('iframe') as HTMLIFrameElement
    expect(iframe.getAttribute('src')).toBe('/sandbox-doc/d1/t1')
    expect(iframe.hasAttribute('srcdoc')).toBe(false)
    expect(iframe.getAttribute('sandbox')).toBe('allow-scripts allow-forms')
  })

  it.each([
    ['a refused stash', { failed: true, stalled: false }],
    ['a first stash that never settled', { failed: false, stalled: true }],
  ])('offers a fresh mint and the agent after %s', async (_label, state) => {
    sandbox.url = null
    Object.assign(sandbox, state)
    const { container } = renderWithProviders(<McpAppFrame payload={payload} />)
    expect(await screen.findByTestId('mcp-app-frame-load-failed', {}, LAZY_WAIT))
      .toHaveTextContent(i18nT('components.mcpAppFrame.load_failed'))
    expect(screen.getByText(i18nT('components.askAgent.ask_the_agent'))).toBeInTheDocument()
    // The notice replaces the held box rather than sitting under an empty one.
    expect(container.querySelector('div[aria-hidden="true"][style]')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.mcpAppFrame.load_retry') }))
    expect(sandbox.retry).toHaveBeenCalledTimes(1)
  })

  it('keeps a showing app in place beside a failed re-mint', async () => {
    sandbox.url = '/sandbox-doc/d1/t1'
    sandbox.failed = true
    const { container } = renderWithProviders(<McpAppFrame payload={payload} />)
    expect(container.querySelector('iframe')).not.toBeNull()
    expect(await screen.findByTestId('mcp-app-frame-load-failed', {}, LAZY_WAIT)).toBeInTheDocument()
  })

  it('shows no notice while a document is on its way', () => {
    sandbox.url = '/sandbox-doc/d1/t1'
    renderWithProviders(<McpAppFrame payload={payload} />)
    expect(screen.queryByTestId('mcp-app-frame-load-failed')).toBeNull()
  })

  it('stashes the app with every origin list the render carries', () => {
    // The stashed document's CSP header is built from these lists alone, which
    // the server checked when it sent the render.
    sandbox.url = '/sandbox-doc/d1/t1'
    sandbox.policies = []
    renderWithProviders(
      <McpAppFrame
        payload={{
          ...payload,
          csp: {
            connectDomains: ['https://api.example.com'],
            resourceDomains: ['https://d7u88p52ruaoh.cloudfront.net'],
            frameDomains: ['https://player.example.com'],
            baseUriDomains: ['https://cdn.example'],
          },
        }}
      />,
    )
    expect(sandbox.policies.at(-1)).toEqual({
      connect: ['https://api.example.com'],
      resource: ['https://d7u88p52ruaoh.cloudfront.net'],
      frame: ['https://player.example.com'],
      base_uri: ['https://cdn.example'],
    })
  })
})

describe('McpAppFrame reloaded onto its spent sandbox-doc URL', () => {
  beforeEach(() => {
    sandbox.url = '/sandbox-doc/d1/t1'
    sandbox.failed = false
    sandbox.stalled = false
    sandbox.mints = 0
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  /** The test DOM gives the opaque frame no usable window, so each frame gets a
   *  stand-in that records the ping and is the `source` its answer comes from. */
  function stubFrame(container: HTMLElement) {
    const frame = container.querySelector('iframe') as HTMLIFrameElement
    const pings: unknown[] = []
    const win = { postMessage: (message: unknown) => pings.push(message) }
    Object.defineProperty(frame, 'contentWindow', { configurable: true, value: win })
    return {
      frame,
      pings,
      load: () => act(() => { fireEvent.load(frame) }),
      answer: () => act(() => {
        const ev = new MessageEvent('message', { data: { type: FRAME_ALIVE_MESSAGE_TYPE } })
        Object.defineProperty(ev, 'source', { value: win })
        window.dispatchEvent(ev)
      }),
    }
  }
  const wait = () => act(() => { vi.advanceTimersByTime(FRAME_ALIVE_TIMEOUT_MS) })

  it('remounts a frame whose document does not answer, with a fresh mint', () => {
    const { container } = renderWithProviders(<McpAppFrame payload={payload} />)
    vi.useFakeTimers()
    const first = stubFrame(container)
    expect(sandbox.mints).toBe(1)
    first.load()
    expect(first.pings).toContainEqual({ type: FRAME_PING_MESSAGE_TYPE })
    wait()
    const next = container.querySelector('iframe')
    expect(next).not.toBeNull()
    expect(next).not.toBe(first.frame)
    expect(sandbox.mints).toBe(2)
  })

  it('leaves a frame whose document answers alone', () => {
    const { container } = renderWithProviders(<McpAppFrame payload={payload} />)
    vi.useFakeTimers()
    const first = stubFrame(container)
    first.load()
    first.answer()
    wait()
    expect(container.querySelector('iframe')).toBe(first.frame)
    expect(sandbox.mints).toBe(1)
  })

  it(`stops remounting after ${FRAME_ALIVE_MAX_RECOVERIES} remounts`, () => {
    const { container } = renderWithProviders(<McpAppFrame payload={payload} />)
    vi.useFakeTimers()
    for (let i = 0; i < FRAME_ALIVE_MAX_RECOVERIES + 2; i++) {
      stubFrame(container).load()
      wait()
    }
    expect(sandbox.mints).toBe(1 + FRAME_ALIVE_MAX_RECOVERIES)
    const last = stubFrame(container)
    last.load()
    wait()
    expect(container.querySelector('iframe')).toBe(last.frame)
    expect(last.pings).toEqual([])
  })
})
