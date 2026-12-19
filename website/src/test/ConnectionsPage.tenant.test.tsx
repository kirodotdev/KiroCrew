// A per-tenant card (Dynatrace) saves its address on EVERY sign-in: the mint reads
// the address from the saved tenant, so a Reconnect that skipped the save would be
// refused with `tenant_not_configured` on an install whose row predates the save.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, waitFor, within } from '@testing-library/react'

const mcpServers = vi.fn()
const mcpCustomGet = vi.fn()
const mcpCustomUpdate = vi.fn()
const mcpCustomAdd = vi.fn()
const connectionsMint = vi.fn()
const connectionsStatus = vi.fn()
const connectionsTenantPut = vi.fn()

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.status = status
      this.body = body
    }
  },
  api: {
    mcpServers: (...a: unknown[]) => mcpServers(...a),
    mcpProbe: () => Promise.resolve([]),
    mcpApply: () => Promise.resolve({ ok: true }),
    mcpCustomAdd: (...a: unknown[]) => mcpCustomAdd(...a),
    mcpCustomGet: (...a: unknown[]) => mcpCustomGet(...a),
    mcpCustomUpdate: (...a: unknown[]) => mcpCustomUpdate(...a),
    mcpOAuthRelay: () => Promise.resolve({ ok: true }),
    connectionsMint: (...a: unknown[]) => connectionsMint(...a),
    connectionsMintState: () => Promise.resolve({ slug: 'dynatrace', state: 'minting', token: 't' }),
    connectionsPremint: () => Promise.resolve({ ok: true, preminting: [] }),
    connectionsStatus: (...a: unknown[]) => connectionsStatus(...a),
    connectionsCancel: () => Promise.resolve({ ok: true }),
    connectionsDisconnect: () => Promise.resolve({ ok: true }),
    connectionsTest: () => Promise.resolve({}),
    connectionsTenantPut: (...a: unknown[]) => connectionsTenantPut(...a),
    connectionsAppManifests: () => Promise.resolve({ schema_version: 1, apps: {} }),
  },
}))

vi.mock('../pages/connections/OAuthAppPanel', async () => {
  const React = await vi.importActual<typeof import('react')>('react')
  return {
    OAuthAppPanel: () => null,
    OAuthDraftsContext: React.createContext<(s: string, d: boolean) => void>(() => {}),
    OAuthClientWrittenContext: React.createContext<(s: string[]) => void>(() => {}),
    OAuthDraftValuesContext: React.createContext({ get: (_k: string) => undefined, set: (_k: string, _v: unknown) => {} }),
  }
})

import { card, mount, server } from './ConnectionsPage.coverageTestUtils'

const ROW_URL = 'https://abc12345.apps.dynatrace.com/platform-reserved/mcp-gateway/v0.1/servers/dynatrace-mcp/mcp'
const SAVED_URL = ROW_URL.replace('abc12345', 'saved99')

function status(over: Record<string, unknown> = {}) {
  return { schema_version: 1, connections: [{ slug: 'dynatrace', status: 'not_connected', grantPresent: false, ...over }] }
}

beforeEach(() => {
  mcpServers.mockReset().mockResolvedValue([])
  mcpCustomAdd.mockReset().mockResolvedValue({ ok: true, added: [], enabled: true })
  mcpCustomGet.mockReset().mockResolvedValue({ name: 'dynatrace', spec: { url: ROW_URL }, enabled: true })
  mcpCustomUpdate.mockReset().mockResolvedValue({ ok: true })
  connectionsMint.mockReset().mockResolvedValue({ ok: true, slug: 'dynatrace', state: 'minting', token: 't' })
  connectionsStatus.mockReset().mockResolvedValue(status())
  connectionsTenantPut.mockReset().mockImplementation((_slug: string, tenant: string) => {
    const label = tenant.includes('saved99') || tenant === 'saved99' ? 'saved99' : 'abc12345'
    return Promise.resolve({ ok: true, slug: 'dynatrace', tenant: label, mcp_url: ROW_URL.replace('abc12345', label) })
  })
})

async function reconnect() {
  const el = await waitFor(() => {
    const found = card('dynatrace')
    expect(found).toHaveAttribute('data-state', 'needs-attention')
    return found
  })
  fireEvent.click(within(el).getByRole('button', { name: /Reconnect/ }))
  await waitFor(() => expect(connectionsMint).toHaveBeenCalledWith('dynatrace'))
}

describe('a per-tenant Reconnect', () => {
  it('saves the tenant from the row the card owns before it mints', async () => {
    mcpServers.mockResolvedValue([server({ name: 'dynatrace', url: ROW_URL, status: 'error', error: 'invalid_grant' })])
    mount()
    await reconnect()

    expect(connectionsTenantPut).toHaveBeenCalledWith('dynatrace', ROW_URL)
    expect(mcpCustomUpdate).toHaveBeenCalledWith('dynatrace', expect.objectContaining({ url: ROW_URL }))
    expect(connectionsTenantPut.mock.invocationCallOrder[0]).toBeLessThan(connectionsMint.mock.invocationCallOrder[0])
  })

  it('falls back to the saved tenant when the row is gone, never an empty one', async () => {
    mcpServers.mockResolvedValue([server({ name: 'dynatrace', url: ROW_URL, status: 'error', error: 'invalid_grant' })])
    // The row vanished between the inventory read and the click: the stored spec
    // read 404s and a fresh inventory has no row, so the card adds a new entry.
    const { ApiError } = await import('../api/client')
    mcpCustomGet.mockRejectedValue(new ApiError(404, 'not found'))
    connectionsStatus.mockResolvedValue(status({ tenant: 'saved99' }))
    mount()
    const el = await waitFor(() => {
      const found = card('dynatrace')
      expect(found).toHaveAttribute('data-state', 'needs-attention')
      return found
    })
    mcpServers.mockResolvedValue([])
    fireEvent.click(within(el).getByRole('button', { name: /Reconnect/ }))
    await waitFor(() => expect(connectionsMint).toHaveBeenCalledWith('dynatrace'))

    const [, sent] = connectionsTenantPut.mock.calls[0]
    expect(sent).toBeTruthy()
    expect(mcpCustomAdd).toHaveBeenCalledWith(
      { dynatrace: expect.objectContaining({ url: expect.stringMatching(/^https:\/\/(abc12345|saved99)\.apps\.dynatrace\.com\//) }) },
      true,
    )
  })

  it('prefers the saved tenant to an empty field on a first Connect', async () => {
    connectionsStatus.mockResolvedValue(status({ tenant: 'saved99', needsClientConfig: false }))
    mount()
    const el = await waitFor(() => card('dynatrace'))
    const connect = await waitFor(() => {
      const button = within(el).getByRole('button', { name: 'Connect' })
      expect(button).toBeEnabled()
      return button
    })
    fireEvent.click(connect)
    await waitFor(() => expect(connectionsMint).toHaveBeenCalledWith('dynatrace'))
    expect(connectionsTenantPut).toHaveBeenCalledWith('dynatrace', 'saved99')
    expect(mcpCustomAdd).toHaveBeenCalledWith(
      { dynatrace: expect.objectContaining({ url: SAVED_URL }) },
      true,
    )
  })
})
