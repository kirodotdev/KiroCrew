// The MCP servers list says when a server set to share is not shared.
//
// Contract under test:
// - a server that waits for an approval is asked about here, and its link opens
//   that question on the Sharing view: the count on MCP Servers leads to this list.
// - any other server on the share list whose launch the gateway refused is named,
//   with a link to the Sharing view.
// - nothing failed, so the line is a warning (role status), with no agent hand-off.
// - both links stay on the page they are on, in Settings as in Customize, and keep
//   its other params.
// - the list comes from the gateway's `share_refused`, which matches a refusal
//   recorded under a slash-named server's alias.
// - a failed status read renders an error notice; a 403 for a non-owner is silent;
//   an expired-session 403 keeps polling.
// - the open notice re-reads status, so a refusal recorded later still shows.
// - a refusal kept for a server no longer on the share list, sharing switched
//   off, or no refusal at all renders nothing.
// - McpTab renders the notice above its server list.
// - the refused names join the way the active language joins a list.
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { render, screen, cleanup, fireEvent, waitFor, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'

const mockApi = vi.hoisted(() => ({
  mcpGatewayStatus: vi.fn(),
  mcpGatewayServers: vi.fn(),
  mcpServers: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  kirocrewConfig: vi.fn(),
  acpBackends: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

import { ApiError } from '../api/apiError'
// `/all` registers the ja and zh-CN catalogs; the vitest setup registers English only.
import { i18next } from '../i18n/all'
import McpShareRefusedNotice, { STATUS_POLL_MS, refusedShares } from '../pages/overview/McpShareRefusedNotice'
import McpTab from '../pages/overview/McpTab'

import { namedCeiling } from './namedCeiling'

const WAIT = { timeout: 5000 }
// Gateway status and the card's server query settle before React updates the notice.
const NOTICE_READY = namedCeiling('NOTICE_READY', 5000)
const managedServer = {
  name: 'alpha-mcp', stub: true, can_stub: true, in_allowlist: true,
  entry_poolable: false, agents: ['kirocrew'], transport: 'stdio', denylisted: false,
}

const status = (over: Record<string, unknown> = {}) => ({
  enabled: true,
  stub: ['alpha-mcp', 'beta-mcp'],
  stub_count: 2,
  running: true,
  ping_ok: true,
  supported: true,
  ...over,
})

function Where() {
  const loc = useLocation()
  return <div data-testid="where">{loc.pathname + loc.search}</div>
}

let lastClient: QueryClient | undefined

function mount(ui: React.ReactNode, entry = '/') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  lastClient = qc
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <QueryClientProvider client={qc}>
        <Routes>
          <Route path="*" element={<>{ui}<Where /></>} />
        </Routes>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpServers.mockResolvedValue([])
  mockApi.mcpGatewayServers.mockResolvedValue({ servers: [] })
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({})
  mockApi.acpBackends.mockResolvedValue({ backends: [] })
})
afterEach(cleanup)

describe('McpShareRefusedNotice', () => {
  it.each([
    ['Customize', '/capabilities?tab=mcp-servers'],
    ['Settings', '/settings/connections/mcp-servers'],
  ])('names every refused server set to share and links to Sharing, on %s', async (_, entry) => {
    mockApi.mcpGatewayStatus.mockResolvedValue(
      status({
        share_refused: { 'beta-mcp': 'changed_needs_reapproval', 'alpha-mcp': 'added_outside_dashboard' },
      }),
    )
    mount(<McpShareRefusedNotice />, entry)
    const notice = await screen.findByTestId('mcp-share-refused', undefined, WAIT)
    expect(notice).toHaveTextContent('2 servers set to share are not shared: alpha-mcp, beta-mcp.')
    expect(notice).toHaveTextContent('Each chat launches its own MCP server.')
    expect(notice).not.toHaveTextContent('Restart gateway')
    fireEvent.click(screen.getByRole('link', { name: 'Open Sharing' }))
    expect(screen.getByTestId('where')).toHaveTextContent(`${entry}${entry.includes('?') ? '&' : '?'}view=sharing`)
  })

  it('is quiet info, not a warning or an error, and offers no agent hand-off', async () => {
    mockApi.mcpGatewayStatus.mockResolvedValue(
      status({ share_refused: { 'alpha-mcp': 'added_outside_dashboard' } }),
    )
    mount(<McpShareRefusedNotice />)
    const notice = await screen.findByTestId('mcp-share-refused', undefined, WAIT)
    expect(notice).toHaveAttribute('role', 'status')
    expect(notice).toHaveAttribute('data-tone', 'info')
    expect(screen.queryByRole('button', { name: /ask the agent/i })).toBeNull()
  })

  it('asks about a server that waits for an approval, and names it nowhere else', async () => {
    mockApi.mcpGatewayServers.mockResolvedValue({ servers: [managedServer] })
    mockApi.mcpGatewayStatus.mockResolvedValue(
      status({
        launch_refused: {
          'alpha-mcp': { reason: 'changed_needs_reapproval', complete: true, expected_launch: 'a:b' },
          'beta-mcp': { reason: 'too_many_launches', complete: false, launch_cap: 32 },
        },
        share_refused: { 'alpha-mcp': 'changed_needs_reapproval', 'beta-mcp': 'too_many_launches' },
      }),
    )
    mount(<McpShareRefusedNotice />)
    await waitFor(() => {
      const notice = screen.getByTestId('mcp-share-refused')
      expect(notice).toHaveTextContent('1 server set to share is not shared: beta-mcp.')
      expect(notice).not.toHaveTextContent('alpha-mcp')
    }, NOTICE_READY)
    const waiting = screen.getByTestId('mcp-share-waiting')
    expect(waiting).toHaveTextContent('Share 1 MCP server across chats? Until you approve, each chat launches its own MCP server.')
    expect(waiting).toHaveTextContent('alpha-mcp')
    expect(waiting).not.toHaveTextContent('beta-mcp')
    fireEvent.click(screen.getByRole('link', { name: 'Review and approve' }))
    expect(screen.getByTestId('where')).toHaveTextContent('/?view=sharing&review=1')
  })

  it('keeps an approvable refusal absent from the card server list', async () => {
    mockApi.mcpGatewayStatus.mockResolvedValue(
      status({
        launch_refused: { 'alpha-mcp': { reason: 'added_outside_dashboard', complete: true, expected_launch: 'a:b' } },
        share_refused: { 'alpha-mcp': 'added_outside_dashboard' },
      }),
    )
    mount(<McpShareRefusedNotice />)
    await waitFor(() => {
      expect(lastClient?.getQueryState(['mcpGatewayServers'])?.status).toBe('success')
      expect(screen.getByTestId('mcp-share-refused')).toHaveTextContent(
        '1 server set to share is not shared: alpha-mcp.',
      )
    }, NOTICE_READY)
  })

  it('keeps an approvable refusal visible until the card server list loads', async () => {
    let resolveServers!: (value: { servers: typeof managedServer[] }) => void
    mockApi.mcpGatewayServers.mockReturnValue(new Promise(resolve => { resolveServers = resolve }))
    mockApi.mcpGatewayStatus.mockResolvedValue(
      status({
        launch_refused: { 'alpha-mcp': { reason: 'changed_needs_reapproval', complete: true, expected_launch: 'a:b' } },
        share_refused: { 'alpha-mcp': 'changed_needs_reapproval' },
      }),
    )
    mount(<McpShareRefusedNotice />)
    expect(await screen.findByTestId('mcp-share-refused', undefined, NOTICE_READY)).toHaveTextContent('alpha-mcp')
    expect(lastClient?.getQueryState(['mcpGatewayServers'])?.status).toBe('pending')
    resolveServers({ servers: [managedServer] })
    await waitFor(() => expect(screen.queryByTestId('mcp-share-refused')).toBeNull(), NOTICE_READY)
  })

  it('only asks when every refused server waits for an approval', async () => {
    mockApi.mcpGatewayServers.mockResolvedValue({ servers: [managedServer] })
    mockApi.mcpGatewayStatus.mockResolvedValue(
      status({
        launch_refused: { 'alpha-mcp': { reason: 'changed_needs_reapproval', complete: true, expected_launch: 'a:b' } },
        share_refused: { 'alpha-mcp': 'changed_needs_reapproval' },
      }),
    )
    mount(<McpShareRefusedNotice />)
    await waitFor(() => {
      expect(lastClient?.getQueryState(['mcpGatewayStatus'])?.status).toBe('success')
      expect(lastClient?.getQueryState(['mcpGatewayServers'])?.status).toBe('success')
      expect(screen.getByTestId('mcp-share-waiting')).toHaveTextContent('alpha-mcp')
      expect(screen.queryByTestId('mcp-share-refused')).toBeNull()
    }, NOTICE_READY)
  })

  it('uses the singular form for one server', async () => {
    mockApi.mcpGatewayStatus.mockResolvedValue(
      status({ share_refused: { 'alpha-mcp': 'added_outside_dashboard' } }),
    )
    mount(<McpShareRefusedNotice />)
    expect(await screen.findByTestId('mcp-share-refused', undefined, WAIT)).toHaveTextContent(
      '1 server set to share is not shared: alpha-mcp.',
    )
  })

  it.each(['ja', 'zh-CN'])('joins the refused names the way %s does', async lng => {
    const previous = i18next.language
    onTestFinished(() => i18next.changeLanguage(previous))
    await i18next.changeLanguage(lng)
    mockApi.mcpGatewayStatus.mockResolvedValue(
      status({ share_refused: { 'beta-mcp': 'changed_needs_reapproval', 'alpha-mcp': 'added_outside_dashboard' } }),
    )
    mount(<McpShareRefusedNotice />)
    expect(await screen.findByTestId('mcp-share-refused', undefined, WAIT)).toHaveTextContent('alpha-mcp、beta-mcp')
  })

  it('is rendered by McpTab', async () => {
    mockApi.mcpGatewayStatus.mockResolvedValue(
      status({ share_refused: { 'alpha-mcp': 'added_outside_dashboard' } }),
    )
    mount(<McpTab />)
    expect(await screen.findByTestId('mcp-share-refused', undefined, WAIT)).toHaveTextContent('alpha-mcp')
  })
})

describe('McpShareRefusedNotice refresh', () => {
  afterEach(() => vi.useRealTimers())

  it('shows a refusal recorded after the tab opened, on the next poll', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    mockApi.mcpGatewayStatus
      .mockResolvedValueOnce(status())
      .mockResolvedValue(status({ share_refused: { 'alpha-mcp': 'changed_needs_reapproval' } }))
    mount(<McpShareRefusedNotice />)
    await waitFor(() => expect(mockApi.mcpGatewayStatus).toHaveBeenCalledTimes(1))
    expect(screen.queryByTestId('mcp-share-refused')).toBeNull()
    await act(() => vi.advanceTimersByTimeAsync(STATUS_POLL_MS))
    expect(await screen.findByTestId('mcp-share-refused', undefined, WAIT)).toHaveTextContent('alpha-mcp')
  })
})

describe('McpShareRefusedNotice read failures', () => {
  it('names a failed status read instead of passing for no refusals', async () => {
    mockApi.mcpGatewayStatus.mockRejectedValue(new Error('network down'))
    mount(<McpShareRefusedNotice />)
    expect(await screen.findByTestId('mcp-share-status-error', undefined, WAIT)).toHaveTextContent(
      'Could not check whether the servers set to share are approved.',
    )
    expect(screen.queryByTestId('mcp-share-refused')).toBeNull()
  })

  it('stays silent when the viewer is not the owner', async () => {
    mockApi.mcpGatewayStatus.mockRejectedValue(new ApiError(403, '{}'))
    mount(<McpShareRefusedNotice />)
    // Settled means retries are spent and the error is final, so a notice that
    // was going to render has rendered.
    await waitFor(
      () => expect(lastClient?.getQueryState(['mcpGatewayStatus'])?.status).toBe('error'),
      WAIT,
    )
    expect(mockApi.mcpGatewayStatus).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('mcp-share-status-error')).toBeNull()
    expect(screen.queryByTestId('mcp-share-refused')).toBeNull()
  })
})

describe('McpShareRefusedNotice session expiry', () => {
  afterEach(() => vi.useRealTimers())

  it('keeps polling through an expired-session 403 and shows a later refusal', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    mockApi.mcpGatewayStatus
      .mockRejectedValueOnce(new ApiError(403, 'session expired', '{}', true))
      .mockRejectedValueOnce(new ApiError(403, 'session expired', '{}', true))
      .mockResolvedValue(status({ share_refused: { 'alpha-mcp': 'added_outside_dashboard' } }))
    mount(<McpShareRefusedNotice />)
    await waitFor(
      () => expect(lastClient?.getQueryState(['mcpGatewayStatus'])?.status).toBe('error'),
      WAIT,
    )
    await act(() => vi.advanceTimersByTimeAsync(STATUS_POLL_MS))
    expect(await screen.findByTestId('mcp-share-refused', undefined, WAIT)).toHaveTextContent('alpha-mcp')
  })
})

describe('refusedShares', () => {
  it('reads the gateway-matched share list, not the raw refusal keys', () => {
    // The gateway matched `npm:@acme/mcp` to the refusal it recorded as `acme-mcp`.
    expect(
      refusedShares(status({
        stub: ['npm:@acme/mcp'],
        launch_refused: { 'acme-mcp': { reason: 'added_outside_dashboard' } },
        share_refused: { 'npm:@acme/mcp': 'added_outside_dashboard' },
      })),
    ).toEqual(['npm:@acme/mcp'])
    expect(
      refusedShares(status({ launch_refused: { 'gone-mcp': { reason: 'added_outside_dashboard' } } })),
    ).toEqual([])
  })

  it('is empty while sharing is switched off', () => {
    expect(
      refusedShares(status({ enabled: false, share_refused: { 'alpha-mcp': 'added_outside_dashboard' } })),
    ).toEqual([])
  })

  it('is empty when the gateway sends no refusals', () => {
    expect(refusedShares(status())).toEqual([])
    expect(refusedShares(undefined)).toEqual([])
  })
})
