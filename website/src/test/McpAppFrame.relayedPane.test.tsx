/**
 * In a relayed remote pane an inline (srcdoc) MCP App document would inherit the
 * pane's URL, which carries the pane's bearer capability, so its script could read
 * it. There the app is stashed and loaded by URL (the relay serves that under a
 * one-document capability), and no frame mounts until that URL lands.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import McpAppFrame from '../components/McpAppFrame'
import type { McpAppRenderPayload } from '../lib/mcpAppSrcdoc'
import { i18nT } from '../i18n/t'

const sandbox = vi.hoisted(() => ({
  url: null as string | null,
  failed: false,
  stalled: false,
  retry: vi.fn(),
  policies: [] as unknown[],
}))

vi.mock('../lib/basePath', async importOriginal => ({
  ...(await importOriginal<typeof import('../lib/basePath')>()),
  isRelayedPane: () => true,
}))
vi.mock('../hooks/useSandboxDoc', () => ({
  useSandboxDoc: (srcdoc: string | null, policy?: unknown) => (sandbox.policies.push(policy), {
    url: srcdoc ? sandbox.url : null,
    failed: sandbox.failed,
    pending: false,
    stalled: sandbox.stalled,
    retry: sandbox.retry,
  }),
}))

// The notice sits behind a React.lazy boundary (McpAppRelayLoadNotice); a cold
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

describe('McpAppFrame in a relayed pane', () => {
  beforeEach(() => {
    sandbox.failed = false
    sandbox.stalled = false
    sandbox.retry.mockClear()
  })

  it('mounts no frame until the stashed document URL lands', () => {
    sandbox.url = null
    const { container } = renderWithProviders(<McpAppFrame payload={payload} />)
    expect(container.querySelector('iframe')).toBeNull()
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
    renderWithProviders(<McpAppFrame payload={payload} />)
    expect(await screen.findByTestId('mcp-app-frame-relay-load-failed', {}, LAZY_WAIT))
      .toHaveTextContent(i18nT('components.mcpAppFrame.relay_load_failed'))
    expect(screen.getByText(i18nT('components.askAgent.ask_the_agent'))).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.mcpAppFrame.relay_load_retry') }))
    expect(sandbox.retry).toHaveBeenCalledTimes(1)
  })

  it('keeps a showing app in place beside a failed re-mint', async () => {
    sandbox.url = '/sandbox-doc/d1/t1'
    sandbox.failed = true
    const { container } = renderWithProviders(<McpAppFrame payload={payload} />)
    expect(container.querySelector('iframe')).not.toBeNull()
    expect(await screen.findByTestId('mcp-app-frame-relay-load-failed', {}, LAZY_WAIT)).toBeInTheDocument()
  })

  it('shows no notice while a document is on its way', () => {
    sandbox.url = '/sandbox-doc/d1/t1'
    renderWithProviders(<McpAppFrame payload={payload} />)
    expect(screen.queryByTestId('mcp-app-frame-relay-load-failed')).toBeNull()
  })

  it('stashes the app with its own sanitized connect and base-uri origins', () => {
    // The stashed document's CSP header must keep what the app's inline frame
    // admits; a malformed origin is dropped as it is there.
    sandbox.url = '/sandbox-doc/d1/t1'
    sandbox.policies = []
    renderWithProviders(
      <McpAppFrame
        payload={{
          ...payload,
          csp: { connectDomains: ['https://esm.sh', 'https://x.example; script-src *'], baseUriDomains: ['https://cdn.example'] },
        }}
      />,
    )
    expect(sandbox.policies.at(-1)).toEqual({ connect: ['https://esm.sh'], base_uri: ['https://cdn.example'] })
  })
})
