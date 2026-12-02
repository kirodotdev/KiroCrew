import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act, cleanup } from '@testing-library/react'

/* ── Mocks: must run before importing the component ── */

const mockApi = vi.hoisted(() => ({
  connectionsMint: vi.fn(),
  connectionsMintState: vi.fn(),
  connectionsMintServer: vi.fn(),
  connectionsMintServerState: vi.fn(),
  mcpOAuthRelay: vi.fn(),
  mcpProbe: vi.fn(),
  mcpOwnerSignIn: vi.fn(),
}))
vi.mock('../api/client', async () => {
  const actual = await vi.importActual<typeof import('../api/client')>('../api/client')
  return { api: mockApi, ApiError: actual.ApiError }
})

import { ApiError } from '../api/apiError'
import McpRowSignIn from '../pages/overview/McpRowSignIn'
import { confirmText, stubAppConfirm } from './appConfirmStub'

const POWER_URL = 'https://mcp.power.example.com/mcp'

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  vi.useFakeTimers()
})

afterEach(() => {
  cleanup()
  vi.runOnlyPendingTimers()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

async function flush() {
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
}

function renderRow() {
  render(<McpRowSignIn target={{ server: 'power-docs' }} serverName="power-docs" confirmUrl={POWER_URL} />)
}

describe('McpRowSignIn with an owner confirmation', () => {
  it('shows the url, records the server once confirmed, then mints for it', async () => {
    const ask = stubAppConfirm(true)
    mockApi.mcpOwnerSignIn.mockResolvedValue({ ok: true, server: 'power-docs' })
    mockApi.connectionsMintServer.mockResolvedValue({ ok: true, slug: 'power-docs', state: 'minting', token: 't1' })
    mockApi.connectionsMintServerState.mockResolvedValue({ slug: 'power-docs', state: 'minting' })
    renderRow()

    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await flush()

    expect(ask).toHaveBeenCalledTimes(1)
    const text = confirmText(ask.mock.calls[0][0])
    expect(text).toContain('power-docs')
    expect(text).toContain(POWER_URL)
    expect(mockApi.mcpOwnerSignIn).toHaveBeenCalledWith('power-docs', POWER_URL)
    expect(mockApi.connectionsMintServer).toHaveBeenCalledWith('power-docs')
    expect(mockApi.mcpOwnerSignIn.mock.invocationCallOrder[0])
      .toBeLessThan(mockApi.connectionsMintServer.mock.invocationCallOrder[0])
  })

  it('records nothing and starts no sign-in when the owner cancels', async () => {
    stubAppConfirm(false)
    renderRow()

    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await flush()

    expect(mockApi.mcpOwnerSignIn).not.toHaveBeenCalled()
    expect(mockApi.connectionsMintServer).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: /Sign in/ })).toBeInTheDocument()
  })

  it('says the address changed when the gateway refuses the url, and mints nothing', async () => {
    stubAppConfirm(true)
    mockApi.mcpOwnerSignIn.mockRejectedValue(
      new ApiError(409, 'url changed', JSON.stringify({ error: 'url changed', code: 'url_changed' })),
    )
    renderRow()

    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await flush()

    expect(screen.getByText(/address changed/)).toBeInTheDocument()
    expect(mockApi.connectionsMintServer).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: /Try again/ })).toBeInTheDocument()
  })

  it('does not ask again on a retry after the confirmed sign-in failed to start', async () => {
    const ask = stubAppConfirm(true)
    mockApi.mcpOwnerSignIn.mockResolvedValue({ ok: true, server: 'power-docs' })
    mockApi.connectionsMintServer
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValue({ ok: true, slug: 'power-docs', state: 'minting', token: 't2' })
    mockApi.connectionsMintServerState.mockResolvedValue({ slug: 'power-docs', state: 'minting' })
    renderRow()

    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await flush()
    fireEvent.click(screen.getByRole('button', { name: /Try again/ }))
    await flush()

    expect(ask).toHaveBeenCalledTimes(1)
    expect(mockApi.mcpOwnerSignIn).toHaveBeenCalledTimes(1)
    expect(mockApi.connectionsMintServer).toHaveBeenCalledTimes(2)
  })

  it('asks again when the url changes after a confirmed sign-in failed to start', async () => {
    const ask = stubAppConfirm(true)
    mockApi.mcpOwnerSignIn.mockResolvedValue({ ok: true, server: 'power-docs' })
    mockApi.connectionsMintServer.mockRejectedValue(new Error('boom'))
    const { rerender } = render(
      <McpRowSignIn target={{ server: 'power-docs' }} serverName="power-docs" confirmUrl={POWER_URL} />,
    )

    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await flush()
    const moved = 'https://moved.power.example.com/mcp'
    rerender(<McpRowSignIn target={{ server: 'power-docs' }} serverName="power-docs" confirmUrl={moved} />)
    fireEvent.click(screen.getByRole('button', { name: /Try again/ }))
    await flush()

    expect(ask).toHaveBeenCalledTimes(2)
    expect(confirmText(ask.mock.calls[1][0])).toContain(moved)
    expect(mockApi.mcpOwnerSignIn).toHaveBeenLastCalledWith('power-docs', moved)
  })

  it('asks nothing for a row the owner record already names', async () => {
    const ask = stubAppConfirm(true)
    mockApi.connectionsMintServer.mockResolvedValue({ ok: true, slug: 'power-docs', state: 'minting', token: 't1' })
    mockApi.connectionsMintServerState.mockResolvedValue({ slug: 'power-docs', state: 'minting' })
    render(<McpRowSignIn target={{ server: 'power-docs' }} serverName="power-docs" />)

    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await flush()

    expect(ask).not.toHaveBeenCalled()
    expect(mockApi.mcpOwnerSignIn).not.toHaveBeenCalled()
    expect(mockApi.connectionsMintServer).toHaveBeenCalledWith('power-docs')
  })
})
