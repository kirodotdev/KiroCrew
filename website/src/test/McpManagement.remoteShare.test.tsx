// MCP Management: a remote server the gateway shares as one session keeps the
// per-server opt-out.
//
// Contract under test:
// - a remote row the gateway reports as `remote_share` (can_stub stays false) draws
//   the same share switch as a stdio row, on while `remote_shared`
// - turning it off writes the same setting a stub row writes (setStub, stub false); turning
//   it back on writes setStub with stub true and NO launch (a remote server has none)
// - a remote row that is not eligible offers no switch
// - both views read the same rows: an actively shared and an opted-out remote server read
//   the same in the Servers view and in the Assessment view
// - "Share all" turns an opted-out remote server back on, without reading a launch
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, cleanup, waitFor, fireEvent, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { McpManagement } from '../pages/settings/McpManagement'
import { remoteShareView } from '../pages/settings/mcpManagementModel'
import { answerBatchPreviewsPerName } from './McpManagementTestUtils'
import { api } from '../api/client'
import { i18nT } from '../i18n/t'

const M = (key: string, vars?: Record<string, unknown>) => i18nT(`pages.mcpManagement.${key}`, vars)

const remote = (over: Record<string, unknown> = {}) => ({
  name: 'files',
  stub: false,
  can_stub: false,
  in_allowlist: false,
  entry_poolable: false,
  agents: ['kirocrew'],
  transport: 'http',
  denylisted: false,
  remote_share: true,
  remote_shared: true,
  ...over,
})

const status = { enabled: true, stub: [], stub_count: 0, running: true, ping_ok: true, supported: true }

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={qc}>
        <McpManagement />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  vi.restoreAllMocks()
  vi.spyOn(api, 'mcpGatewayFootprint').mockResolvedValue({ using_now_bytes: null, with_sharing_bytes: null, open_chats: 0, stale_chats: [] } as never)
  answerBatchPreviewsPerName()
  vi.spyOn(api, 'mcpGatewayStatus').mockResolvedValue(status as never)
})
afterEach(cleanup)

describe('remoteShareView', () => {
  it('draws an eligible remote row as one that can be switched off, and leaves others alone', () => {
    const shared = remoteShareView(remote() as never)
    expect(shared.can_stub && shared.stub).toBe(true)
    expect(remoteShareView(remote({ remote_shared: false }) as never).stub).toBe(false)
    const plain = remote({ remote_share: false })
    expect(remoteShareView(plain as never)).toBe(plain)
  })
})

describe('McpManagement remote share row', () => {
  it('shows the opt-out switch for a shared remote server and writes stub false', async () => {
    vi.spyOn(api, 'mcpGatewayServers').mockResolvedValue({ servers: [remote()] } as never)
    const setStub = vi.spyOn(api, 'mcpGatewaySetStub').mockResolvedValue({ ok: true, name: 'files', stub: false } as never)

    mount()
    const sw = await screen.findByRole('switch', { name: `${M('share_toggle')} files` }, { timeout: 5000 })
    expect(sw.getAttribute('aria-checked')).toBe('true')
    fireEvent.click(sw)

    await waitFor(() => expect(setStub).toHaveBeenCalledWith('files', false, undefined))
  })

  it('offers no switch for a remote server the gateway does not share', async () => {
    vi.spyOn(api, 'mcpGatewayServers').mockResolvedValue({ servers: [remote({ remote_share: false, remote_shared: false })] } as never)

    mount()
    await screen.findByText('files', undefined, { timeout: 5000 })
    expect(screen.queryByRole('switch', { name: `${M('share_toggle')} files` })).toBeNull()
  })

  it('shows an opted-out remote server per chat, with its switch off', async () => {
    vi.spyOn(api, 'mcpGatewayServers').mockResolvedValue({ servers: [remote({ remote_shared: false, declined: true })] } as never)

    mount()
    const sw = await screen.findByRole('switch', { name: `${M('share_toggle')} files` }, { timeout: 5000 })
    expect(sw.getAttribute('aria-checked')).toBe('false')
    expect((sw as HTMLButtonElement).disabled).toBe(false)
  })

  it('switches back on with no launch to read: setStub true, no preview', async () => {
    const rows = [remote({ remote_shared: false, declined: true })]
    vi.spyOn(api, 'mcpGatewayServers').mockResolvedValue({ servers: rows } as never)
    const preview = vi.spyOn(api, 'mcpGatewayLaunchPreview')
    const setStub = vi.spyOn(api, 'mcpGatewaySetStub').mockResolvedValue({ ok: true, name: 'files', stub: true, sharing_on: true } as never)

    mount()
    fireEvent.click(await screen.findByRole('switch', { name: `${M('share_toggle')} files` }, { timeout: 5000 }))

    await waitFor(() => expect(setStub).toHaveBeenCalledWith('files', true, undefined))
    expect(preview).not.toHaveBeenCalled()
  })

  it('reads the same state in the Servers and the Assessment view', async () => {
    for (const [shared, label] of [[true, M('state_shared')], [false, M('state_direct')]] as const) {
      cleanup()
      vi.spyOn(api, 'mcpGatewayServers').mockResolvedValue({ servers: [remote({ remote_shared: shared, declined: !shared })] } as never)
      mount()
      const row = (await screen.findByText('files', undefined, { timeout: 5000 })).closest('tr') as HTMLElement
      expect(within(row).getByText(label)).toBeTruthy()
      fireEvent.mouseDown(await screen.findByRole('tab', { name: M('view_assessment') }))
      fireEvent.mouseUp(screen.getByRole('tab', { name: M('view_assessment') }))
      const assessed = (await screen.findAllByText('files', undefined, { timeout: 5000 })).map(n => n.closest('tr')).find(r => r && r !== row) as HTMLElement
      expect(within(assessed).getByText(label)).toBeTruthy()
    }
  })

  it('turns an opted-out remote server back on with Share all, reading no launch', async () => {
    vi.spyOn(api, 'mcpGatewayServers').mockResolvedValue({
      servers: [remote({ measure_due: false }), remote({ name: 'other', remote_shared: false, declined: true, measure_due: false })],
    } as never)
    const preview = vi.spyOn(api, 'mcpGatewayLaunchPreviews')
    vi.spyOn(api, 'mcpMeasureProgress').mockResolvedValue({ running: false, done: 0, total: 0, error: '' } as never)
    const setStub = vi.spyOn(api, 'mcpGatewaySetStub').mockResolvedValue({ ok: true, name: 'other', stub: true } as never)
    vi.spyOn(api, 'mcpGatewayApplyStubs').mockResolvedValue({ ok: true, stub_servers: [] } as never)

    mount()
    await screen.findByText('other', undefined, { timeout: 5000 })
    fireEvent.click(await screen.findByRole('button', { name: M('enable_all') }, { timeout: 5000 }))
    fireEvent.click(await screen.findByRole('button', { name: M('share_all_confirm', { count: 1 }) }, { timeout: 5000 }))

    await waitFor(() => expect(setStub).toHaveBeenCalledWith('other', true))
    expect(preview).not.toHaveBeenCalled()
  })
})
