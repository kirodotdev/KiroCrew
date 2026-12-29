// MCP Management: a remote server the gateway shares as one session keeps the
// per-server opt-out.
//
// Contract under test:
// - a remote row the gateway reports as `remote_share` (can_stub stays false) draws
//   the same share switch as a stdio row, on while `remote_shared`
// - turning it off writes the same setting a stub row writes (setStub, stub false)
// - a remote row that is not eligible, or one opted out, offers no switch to turn on
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, cleanup, waitFor, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { McpManagement } from '../pages/settings/McpManagement'
import { remoteShareView } from '../pages/settings/mcpManagementModel'
import { answerBatchPreviewsPerName } from './McpManagementTestUtils'
import { api } from '../api/client'
import { i18nT } from '../i18n/t'

const M = (key: string) => i18nT(`pages.mcpManagement.${key}`)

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

  it('shows an opted-out remote server per chat, with its switch off and not turn-on-able', async () => {
    vi.spyOn(api, 'mcpGatewayServers').mockResolvedValue({ servers: [remote({ remote_shared: false, declined: true })] } as never)

    mount()
    const sw = await screen.findByRole('switch', { name: `${M('share_toggle')} files` }, { timeout: 5000 })
    expect(sw.getAttribute('aria-checked')).toBe('false')
    expect((sw as HTMLButtonElement).disabled).toBe(true)
  })
})
