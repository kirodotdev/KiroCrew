import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, onTestFinished, vi } from 'vitest'
import { server } from '../../../integration/mocks/server'
import { renderWithProviders } from '../../test/helpers'
import ConnectedServerEnvironments from './ConnectedServerEnvironments'
import { serverAddressCandidates } from '../../components/ConnectServerDialog'
import type { ConnectedServer } from '../../api/client'

const SID = 'ps-aaaaaaaaaaaa'
const serverA: ConnectedServer = {
  id: SID, url: 'https://crews.example.com', name: 'Example Crews', signedIn: true,
  member: { name: 'Ada', email: 'ada@example.com' },
}

function answers(servers: ConnectedServer[]) {
  server.use(
    http.get('*/api/connected-servers', () => HttpResponse.json({ servers })),
    http.get(`*/api/connected-servers/${SID}/pools`, () => HttpResponse.json({
      off: false,
      pools: [{ id: `${SID}_p-build`, name: 'Build', provider: 'connected_server_pool', workdir: '', server: 'Example Crews', free: 3, machines: 'x86_64 · Linux' }],
    })),
    http.get(`*/api/connected-servers/${SID}/harness-sign-ins`, () => HttpResponse.json({
      harnesses: [], suggested: { claude: ['ANTHROPIC_API_KEY'] }, onThisComputer: { claude: ['ANTHROPIC_API_KEY'] },
    })),
  )
}

describe('ConnectedServerEnvironments', () => {
  it("shows a connected server's runner pools and its harness sign-ins", async () => {
    answers([serverA])
    renderWithProviders(<ConnectedServerEnvironments />)
    const pool = await screen.findByTestId('connected-server-pool')
    expect(pool).toHaveTextContent('Build')
    expect(pool).toHaveTextContent('x86_64 · Linux · 3 free')
    expect(await screen.findByTestId('harness-sign-in-row')).toHaveAttribute('data-harness', 'claude')
    const row = screen.getByTestId('connected-server')
    expect(within(row).getByTestId('connected-server-address')).toHaveTextContent('crews.example.com')
    expect(row).toHaveTextContent('Signed in as Ada')
    expect(row).not.toHaveTextContent('Example Crews')
  })

  it('re-reads every card at once on Refresh, without submitting the page', async () => {
    answers([serverA])
    let pools = [{ id: `${SID}_p-build`, name: 'Build', free: 3, machines: 'x86_64 · Linux' }]
    let onThisComputer: Record<string, string[]> = { claude: ['ANTHROPIC_API_KEY'] }
    server.use(
      http.get(`*/api/connected-servers/${SID}/pools`, () => HttpResponse.json({ off: false, pools })),
      http.get(`*/api/connected-servers/${SID}/harness-sign-ins`, () => HttpResponse.json({ harnesses: [], suggested: {}, onThisComputer })),
    )
    const outerSubmit = vi.fn((e: { preventDefault: () => void }) => e.preventDefault())
    renderWithProviders(<form onSubmit={outerSubmit}><ConnectedServerEnvironments /></form>)
    expect(await screen.findAllByTestId('connected-server-pool')).toHaveLength(1)
    expect(await screen.findAllByTestId('harness-sign-in-row')).toHaveLength(1)
    pools = [...pools, { id: `${SID}_p-mac`, name: 'Macs', free: 1, machines: 'arm64 · macOS' }]
    onThisComputer = { ...onThisComputer, codex: ['OPENAI_API_KEY'] }
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }))
    await waitFor(() => {
      expect(screen.getAllByTestId('connected-server-pool')).toHaveLength(2)
      expect(screen.getAllByTestId('harness-sign-in-row')).toHaveLength(2)
    })
    expect(outerSubmit).not.toHaveBeenCalled()
  })

  it('shows a new runner by itself while the card stays open', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    answers([serverA])
    let free = 3
    server.use(http.get(`*/api/connected-servers/${SID}/pools`, () => HttpResponse.json({
      off: false, pools: [{ id: `${SID}_p-build`, name: 'Build', free, machines: 'x86_64 · Linux' }],
    })))
    renderWithProviders(<ConnectedServerEnvironments />)
    expect(await screen.findByTestId('connected-server-pool')).toHaveTextContent('3 free')
    free = 4
    await act(() => vi.advanceTimersByTimeAsync(15_000))
    await waitFor(() => expect(screen.getByTestId('connected-server-pool')).toHaveTextContent('4 free'))
  })

  it('reads an address with no scheme inside the settings form, never submitting the page', async () => {
    answers([])
    const tried: string[] = []
    server.use(http.post('*/api/connected-servers/probe', async ({ request }) => {
      const { url } = await request.json() as { url: string }
      tried.push(url)
      // This machine's trial server answers on https only here: http is tried first.
      if (url.startsWith('http://')) return HttpResponse.json({ error: 'unreachable', code: 'UNREACHABLE' }, { status: 502 })
      return HttpResponse.json({ id: 'ps-bbbbbbbbbbbb', server: { url, productName: 'Trial', providers: [] } })
    }))
    // In Settings the steps render inside the Session Environments form.
    const outerSubmit = vi.fn((e: { preventDefault: () => void }) => e.preventDefault())
    renderWithProviders(<form onSubmit={outerSubmit}><ConnectedServerEnvironments /></form>)
    const empty = await screen.findByTestId('remote-profile-empty')
    const field = within(empty).getByTestId('connected-server-url')
    expect(field.closest('form')?.querySelector('form')).toBeNull()
    fireEvent.change(field, { target: { value: 'localhost:8443' } })
    fireEvent.keyDown(field, { key: 'Enter' })
    expect(await within(empty).findByTestId('connected-server-identity')).toHaveTextContent('https://localhost:8443')
    expect(tried).toEqual(['http://localhost:8443', 'https://localhost:8443'])
    expect(outerSubmit).not.toHaveBeenCalled()
  })

  // Real keystrokes: fireEvent.change sets the value even when a keydown handler
  // cancels the key, so it cannot see a field nobody can type in.
  it('takes the address and the sign-in code as typed, Enter submitting each', async () => {
    answers([])
    const finished: unknown[] = []
    const info = { url: 'https://crews.example.com', productName: 'Trial', providers: [] }
    server.use(
      http.post('*/api/connected-servers/probe', () => HttpResponse.json({ id: 'ps-bbbbbbbbbbbb', server: info })),
      http.post('*/api/connected-servers/connect', () => HttpResponse.json({ state: 'st', authorizeUrl: 'https://crews.example.com/authorize', pasteCode: true })),
      http.post('*/api/connected-servers/connect/finish', async ({ request }) => {
        finished.push(await request.json())
        return HttpResponse.json({ error: 'invalid', code: 'INVALID_CODE' }, { status: 400 })
      }),
    )
    const tab = { opener: null, location: { replace: vi.fn() }, close: vi.fn() }
    const open = vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    try {
      const user = userEvent.setup()
      renderWithProviders(<ConnectedServerEnvironments />)
      const field = await screen.findByTestId('connected-server-url')
      await user.type(field, 'crews.example.com')
      expect(field).toHaveValue('crews.example.com')
      await user.keyboard('{Enter}')
      await user.click(await screen.findByTestId('connected-server-sign-in'))
      const code = await screen.findByTestId('connected-server-code')
      await user.type(code, 'ABCD')
      expect(code).toHaveValue('ABCD')
      await user.keyboard('{Enter}')
      await vi.waitFor(() => expect(finished).toHaveLength(1))
      expect(finished[0]).toMatchObject({ code: 'ABCD' })
    } finally {
      open.mockRestore()
    }
  })

  it('takes https for an address with no scheme, http first only on this machine', () => {
    expect(serverAddressCandidates(' crews.example.com/ ')).toEqual(['https://crews.example.com'])
    expect(serverAddressCandidates('localhost:8443')).toEqual(['http://localhost:8443', 'https://localhost:8443'])
    expect(serverAddressCandidates('127.0.0.1')).toEqual(['http://127.0.0.1', 'https://127.0.0.1'])
    expect(serverAddressCandidates('[::1]:8443')).toEqual(['http://[::1]:8443', 'https://[::1]:8443'])
    expect(serverAddressCandidates('http://localhost:8443')).toEqual(['http://localhost:8443'])
  })

  it('starts with the sign-in in place, nothing to add first', async () => {
    answers([])
    renderWithProviders(<ConnectedServerEnvironments />)
    const empty = await screen.findByTestId('remote-profile-empty')
    expect(within(empty).getByTestId('connected-server-url')).toBeVisible()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.queryByTestId('connected-server-add')).toBeNull()
    expect(within(empty).queryByRole('button', { name: 'Cancel' })).toBeNull()
  })

  it('opens Connect a server in place and cancels back', async () => {
    answers([serverA])
    renderWithProviders(<ConnectedServerEnvironments />)
    const add = await screen.findByTestId('connected-server-add')
    expect(add).toHaveTextContent('Connect a server')
    fireEvent.click(add)
    const added = await screen.findByTestId('remote-profile-new')
    expect(within(added).getByTestId('connected-server-url')).toBeVisible()
    expect(screen.queryByRole('dialog')).toBeNull()
    fireEvent.click(within(added).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByTestId('remote-profile-new')).toBeNull()
  })

  it('asks to connect again instead of listing pools when the sign-in is gone', async () => {
    answers([{ ...serverA, signedIn: false }])
    renderWithProviders(<ConnectedServerEnvironments />)
    const row = await screen.findByTestId('connected-server')
    expect(within(row).getByTestId('connected-server-reconnect')).toBeVisible()
    expect(within(row).queryByTestId('connected-server-pools')).toBeNull()
    fireEvent.click(within(row).getByTestId('connected-server-reconnect'))
    expect(await within(row).findByTestId('connected-server-connect-inline')).toBeVisible()
    expect(screen.queryByRole('dialog')).toBeNull()
  })
})
