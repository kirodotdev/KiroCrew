import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, within } from '@testing-library/react'
import type { McpServer } from '../types'

/* ── Mocks: must run before importing the component ── */
const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  kirocrewConfig: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

import { openDetails, renderMcpTab } from './McpTabTestUtils'

const server = (overrides: Partial<McpServer>): McpServer => ({
  name: 'example-apps',
  command: 'example-mcp-program',
  status: 'ok',
  source: 'kiro-global',
  enabled: true,
  tools: [],
  ...overrides,
})

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({})
})

describe("McpTab: the sites a server's apps may reach", () => {
  it('lists each kind of origin and the declared entries that were not allowed', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server({
        appOrigins: {
          connectDomains: ['https://api.example.com'],
          resourceDomains: ['https://d111111abcdef8.cloudfront.net', 'https://cdn.example.com'],
          frameDomains: [],
          baseUriDomains: ['https://base.example.com'],
          rejected: [
            { field: 'resourceDomains', value: 'https://*.com', reason: 'too_broad' },
            { field: 'connectDomains', value: 'https://127.0.0.1:5476', reason: 'local_address' },
          ],
        },
      }),
    ])
    renderMcpTab()
    const details = await openDetails('example-apps')
    const origins = within(details).getByTestId('mcp-app-origins')
    expect(within(details).getByText('Apps reach')).toBeInTheDocument()
    const kind = (k: string) => origins.querySelector<HTMLElement>(`[data-kind="${k}"]`)
    const parts = (el: HTMLElement | null) => Array.from(el?.children ?? []).map(c => c.textContent)
    expect(parts(kind('connectDomains'))).toEqual(['Connects to', 'https://api.example.com'])
    expect(parts(kind('resourceDomains'))).toEqual([
      'Loads from',
      'https://d111111abcdef8.cloudfront.net',
      'https://cdn.example.com',
    ])
    expect(parts(kind('baseUriDomains'))).toEqual(['Base URL', 'https://base.example.com'])
    // A kind the apps declared nothing for has no line.
    expect(kind('frameDomains')).toBeNull()
    expect(parts(within(origins).getByTestId('mcp-app-origins-dropped'))).toEqual([
      'Not allowed',
      'https://*.com (too broad)',
      'https://127.0.0.1:5476 (a local address)',
    ])
  })

  it('shows no line for a server whose apps declared no origin', async () => {
    mockApi.mcpServers.mockResolvedValue([server({})])
    renderMcpTab()
    await openDetails('example-apps')
    expect(screen.queryByTestId('mcp-app-origins')).toBeNull()
    expect(screen.queryByText('Apps reach')).toBeNull()
  })

  it('offers nothing to approve: the origins are read-only', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server({
        appOrigins: {
          connectDomains: ['https://api.example.com'],
          resourceDomains: [],
          frameDomains: [],
          baseUriDomains: [],
          rejected: [],
        },
      }),
    ])
    renderMcpTab()
    const details = await openDetails('example-apps')
    const origins = within(details).getByTestId('mcp-app-origins')
    expect(within(origins).queryByRole('button')).toBeNull()
    expect(within(origins).queryByRole('checkbox')).toBeNull()
    expect(within(origins).queryByRole('switch')).toBeNull()
  })
})

describe("McpTab: dropped entries past the shown ones", () => {
  it('says how many more were dropped than the list shows', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server({
        appOrigins: {
          connectDomains: [],
          resourceDomains: [],
          frameDomains: [],
          baseUriDomains: [],
          rejected: [{ field: 'connectDomains', value: 'http://a.example', reason: 'not_an_origin' }],
          rejectedOmitted: 8,
        },
      }),
    ])
    renderMcpTab()
    const details = await openDetails('example-apps')
    expect(within(details).getByTestId('mcp-app-origins-dropped-more')).toHaveTextContent('8 more not shown')
  })
})
