/**
 * A Retry drawn next to its ErrorNotice (outside it) hides while the gateway
 * is offline and the offline band is on the page, exactly as its notice does
 * (#48925). Online, the same failure shows both. One row per wrapped site in
 * the memory pages, the crews viewport and the MCP browser.
 *
 * Only a failure a gateway call produced hides. Each gateway row's read rejects
 * the way api/client.ts rejects: the failure is journaled as `api` and its
 * report pinned. A failure the gateway did not produce (a crew's own tunnel, an
 * outside catalog the gateway answered about) keeps its notice and its Retry.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactElement } from 'react'

const { mockApi, MockApiError } = vi.hoisted(() => {
  class MockApiError extends Error {
    readonly status: number
    constructor(status: number, message: string) {
      super(message)
      this.name = 'ApiError'
      this.status = status
    }
  }
  return {
    MockApiError,
    mockApi: {
      // MemoryGraphTab
      memoryGraphOverview: vi.fn(), memoryGraphNodes: vi.fn(), memoryGraphSearch: vi.fn(), memoryGraphSelect: vi.fn(),
      memoryRecords: vi.fn(), memoryRecordHistory: vi.fn(),
      // MemoryAudit
      memoryEvents: vi.fn(),
      // InstancesViewport
      listInstances: vi.fn(), connectInstance: vi.fn(), disconnectInstance: vi.fn(), updateInstance: vi.fn(),
      addInstance: vi.fn(), refreshInstanceToken: vi.fn(), themes: vi.fn(), relayViewerCrews: vi.fn(),
      // McpBrowserModal
      mcpDiscover: vi.fn(), mcpDiscoverDetail: vi.fn(), mcpDiscoverInstall: vi.fn(),
    },
  }
})
vi.mock('../api/client', () => ({ api: mockApi, ApiError: MockApiError }))
// The graph's canvas never starts here: only the failed first read is drawn.
vi.mock('@cosmos.gl/graph', () => ({ Graph: class { constructor() { throw new Error('no WebGL') } } }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))
vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => false) }))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))

import { renderWithProviders, createTestStore } from './helpers'
import { i18nT } from '../i18n/t'
import MemoryGraphTab from '../pages/overview/MemoryGraphTab'
import MemoryAudit from '../pages/overview/memoryPage/MemoryAudit'
import { RecordHistory } from '../pages/overview/memoryRecordParts'
import InstancesViewport from '../components/InstancesViewport'
import McpBrowserModal from '../components/McpBrowserModal'
import type { MemoryRecord } from '../types/memoryEditing'
import {
  __resetErrorJournalForTests,
  __resetGatewayConnectedForTests,
  attachReport,
  recordError,
  registerOfflineBand,
  setGatewayConnected,
} from '../utils/errorReport'

const never = () => new Promise<never>(() => {})
/** A failed read as api/client.ts hands it back: journaled as a gateway (`api`) failure, report pinned. */
const gatewayError = (message: string, status: number, endpoint: string) =>
  attachReport(Object.assign(new Error(message), { status }), recordError({ source: 'api', message, status, endpoint }))
/** A refusal the memory reads do not retry, so the failure shows on the first answer. */
const settled = (message: string, endpoint: string) => gatewayError(message, 409, endpoint)
const withQuery = (ui: ReactElement) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
}

interface Site {
  name: string
  /** Puts the component on screen in the failed state; resolves once the notice is drawn. */
  mount: () => Promise<HTMLElement>
  retry: () => HTMLElement | null
  /** The failure came from a gateway call, so it hides offline; otherwise notice and Retry stay. */
  gateway: boolean
}

const SITES: Site[] = [
  {
    name: 'MemoryGraphTab.tsx:1518 overview read failed',
    mount: async () => {
      mockApi.memoryGraphOverview.mockRejectedValue(gatewayError('graph read down', 500, '/api/memory/graph/overview'))
      withQuery(<MemoryGraphTab store="member-a" />)
      return screen.findByTestId('memory-graph-load-error')
    },
    retry: () => screen.queryByRole('button', { name: i18nT('pages.overview.memoryGraphTab.retry') }),
    gateway: true,
  },
  {
    name: 'MemoryAudit.tsx:202 event log read failed',
    mount: async () => {
      mockApi.memoryEvents.mockRejectedValue(settled('audit read down', '/api/memory/events'))
      renderWithProviders(<MemoryAudit store="reviewer" />)
      return screen.findByText('audit read down')
    },
    retry: () => screen.queryByRole('button', { name: i18nT('memoryV2.retry_read') }),
    gateway: true,
  },
  {
    name: 'memoryRecordParts.tsx:152 record history read failed',
    mount: async () => {
      mockApi.memoryRecordHistory.mockRejectedValue(settled('history read down', '/api/memory/records/7/history'))
      const row = { id: 7, kind: 'fact', key: 'user.k', value: 'v' } as unknown as MemoryRecord
      withQuery(<RecordHistory store="default" row={row} onProposal={() => {}} onKeepCurrent={() => {}} onRestore={() => {}} />)
      return screen.findByText('history read down')
    },
    retry: () => screen.queryByRole('button', { name: i18nT('memoryV2.retry_read') }),
    gateway: true,
  },
  {
    // The gateway answered; the crew's own ssh tunnel failed (a `system` report).
    name: 'InstancesViewport.tsx:1888 crew panel error, not a gateway failure',
    mount: async () => {
      mockApi.listInstances.mockResolvedValue({
        instances: [{
          id: 'cd-1', name: 'Cloud One', ssh_host: 'cd-1-alias', remote_port: 7777, local_port: 0, ttl: '20h', remote_bin: '',
          was_connected: true,
          status: { instance_id: 'cd-1', state: 'error', error: 'ssh unreachable', remote_port: 7777 },
        }],
        warm_set_cap: 5,
      })
      mockApi.connectInstance.mockReturnValue(never())
      mockApi.themes.mockResolvedValue({ themes: [] })
      mockApi.relayViewerCrews.mockResolvedValue({ crews: [] })
      const store = createTestStore({
        instances: { warm: { 'cd-1': { port: 7778, token: 'tok' } }, activeId: 'cd-1', mru: ['cd-1'], unread: {}, ready: {} },
      })
      renderWithProviders(<InstancesViewport />, { store })
      return screen.findByTestId('instances-viewport-panel-error')
    },
    retry: () => screen.queryByRole('button', { name: /retry/i }),
    gateway: false,
  },
  {
    // The gateway answered; the outside catalogs it asked timed out.
    name: 'McpBrowserModal.tsx:81 every catalog failed, not a gateway failure',
    mount: async () => {
      mockApi.mcpDiscover.mockResolvedValue({
        results: [],
        providers: ['official'],
        provider_outcomes: [{ name: 'official', display_name: 'MCP Registry', status: 'timeout' }],
      })
      withQuery(<McpBrowserModal open onClose={() => {}} />)
      fireEvent.change(screen.getByRole('combobox', { name: 'Search MCP servers' }), { target: { value: 'widgets' } })
      return screen.findByTestId('mcp-browser-provider-error')
    },
    retry: () => screen.queryByRole('button', { name: 'Retry' }),
    gateway: false,
  },
]

describe('a Retry beside its notice goes or stays with the notice while offline', () => {
  let unmountBand: () => void
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    __resetErrorJournalForTests()
    __resetGatewayConnectedForTests()
    unmountBand = registerOfflineBand()
    // The audit list pages on scroll; nothing scrolls here.
    vi.stubGlobal('IntersectionObserver', class { observe() {} disconnect() {} unobserve() {} takeRecords() { return [] } })
    for (const fn of [mockApi.memoryGraphNodes, mockApi.memoryGraphSearch, mockApi.memoryGraphSelect, mockApi.memoryRecords]) fn.mockReturnValue(never())
    mockApi.memoryRecordHistory.mockReturnValue(never())
  })
  afterEach(() => {
    // Unmount first: the resets below would otherwise re-render mounted notices outside act.
    cleanup()
    unmountBand()
    vi.unstubAllGlobals()
    __resetErrorJournalForTests()
    __resetGatewayConnectedForTests()
  })

  it.each(SITES.map(site => [site.name, site] as const))('%s', async (_name, site) => {
    const notice = await site.mount()
    // Online: the failure shows its notice and the Retry beside it.
    expect(notice).toBeInTheDocument()
    expect(site.retry()).toBeInTheDocument()

    act(() => { setGatewayConnected(false) })
    if (site.gateway) {
      expect(notice).not.toBeInTheDocument()
      expect(site.retry()).toBeNull()
    } else {
      expect(notice).toBeInTheDocument()
      expect(site.retry()).toBeInTheDocument()
    }
  })
})
