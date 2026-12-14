/**
 * Evidence for the MCP Servers table's failing rows keeping their last tools.
 *
 * Mounts the REAL McpTab out of `src/` against a stubbed `fetch`. The stub serves
 * two quarantined servers whose last good probe saw tools:
 *
 *   - `local-http`: a probe that just ran and failed to connect
 *   - `slow-server`: a pass that skipped it, showing its last failure, a timeout
 *
 * Every other API call answers an empty object.
 *
 *   ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n'
import McpTab from '../src/pages/overview/McpTab'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const lastFailedAt = Date.now() / 1000 - 120

const SERVERS = [
  {
    name: 'local-http',
    command: '',
    url: 'http://127.0.0.1:8901/mcp',
    status: 'error',
    error: 'Cannot connect to host 127.0.0.1:8901 ssl:default [Connect call failed]',
    source: 'mcp.json',
    enabled: true,
    tools: ['search', 'fetch', 'list'],
    probeFailures: 3,
    probeFailing: true,
    lastError: 'Cannot connect to host 127.0.0.1:8901 ssl:default [Connect call failed]',
    lastFailedAt,
  },
  {
    name: 'slow-server',
    command: 'slow-mcp',
    status: 'outdated',
    error: '',
    source: 'mcp.json',
    enabled: true,
    tools: ['a', 'b', 'c', 'd'],
    probeFailures: 4,
    probeFailing: true,
    lastError: 'timeout',
    lastErrorHint: 'timeout',
    lastFailedAt,
  },
]

const json = (body: unknown) =>
  new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })

window.fetch = async (input: RequestInfo | URL) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  const path = new URL(url, location.origin).pathname
  if (path === '/api/mcp') return json(SERVERS)
  if (path === '/api/mcp/scopes') return json({ scopes: [] })
  // The open tool list reads its grants; `{}` has no `grants` and crashes it.
  if (path === '/api/security/tool-grants') return json({ grants: [] })
  return json({})
}

initI18n('en')

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })

createRoot(document.getElementById('root')!).render(
  <div data-capture-root className="bg-bg text-text p-5" style={{ width: 1180 }}>
    <MemoryRouter>
      <QueryClientProvider client={qc}>
        <McpTab />
      </QueryClientProvider>
    </MemoryRouter>
  </div>,
)
