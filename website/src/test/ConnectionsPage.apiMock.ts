// The gateway the Connections layout and setup tests drive: every method the page
// calls, with an answer for a machine that has no connection yet. A test file
// mocks `../api/client` with `clientModule`, and its `beforeEach` runs
// `vi.resetAllMocks()` and then `setGatewayDefaults()`.
import { vi } from 'vitest'
import type { ConnectionOAuthClient, ConnectionStatus } from '../api/client/connections'
import type { McpServer } from '../types'

/** One status row, with the fields the gateway adds for access tokens. */
type StatusRow = ConnectionStatus & { authKind?: 'oauth' | 'token'; accessTokenSupported?: boolean }
/** One saved-keys row; `source: 'registry'` is the app Kiro Crew ships. */
type ClientRow = ConnectionOAuthClient & { source?: string }

export class ApiError extends Error {
  status: number
  body: string
  constructor(status: number, message: string, body = '') {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.body = body
  }
}

export const gateway = {
  mcpServers: vi.fn(),
  mcpProbe: vi.fn(),
  mcpApply: vi.fn(),
  mcpCustomAdd: vi.fn(),
  mcpCustomGet: vi.fn(),
  mcpCustomUpdate: vi.fn(),
  mcpOAuthRelay: vi.fn(),
  mcpToggleTool: vi.fn(),
  mcpToolGrants: vi.fn(),
  mcpToolGrantSet: vi.fn(),
  viewerOwnerOk: vi.fn(),
  viewerOwnerOnlyActions: vi.fn(),
  connectionsMint: vi.fn(),
  connectionsMintState: vi.fn(),
  connectionsPremint: vi.fn(),
  connectionsStatus: vi.fn(),
  connectionsCancel: vi.fn(),
  connectionsDisconnect: vi.fn(),
  connectionsTest: vi.fn(),
  connectionsAppManifests: vi.fn(),
  connectionsOAuthClients: vi.fn(),
  connectionsOAuthClientSave: vi.fn(),
  connectionsOAuthClientDelete: vi.fn(),
}

export const clientModule = { ApiError, api: gateway }

/** The access-token calls, which the page makes through its own module. */
export const tokens = { save: vi.fn(), remove: vi.fn() }

export function setGatewayDefaults(): void {
  setServers([])
  setStatus([])
  setClients([])
  gateway.mcpApply.mockResolvedValue({ ok: true })
  gateway.mcpCustomAdd.mockResolvedValue({ ok: true, added: [], enabled: true })
  gateway.mcpCustomGet.mockImplementation(async (name: string) => ({ name, spec: {}, enabled: true }))
  gateway.mcpCustomUpdate.mockResolvedValue({ ok: true })
  gateway.mcpOAuthRelay.mockResolvedValue({ ok: true })
  gateway.mcpToggleTool.mockResolvedValue({ ok: true })
  gateway.mcpToolGrants.mockResolvedValue({ grants: [] })
  gateway.mcpToolGrantSet.mockResolvedValue({ grants: [] })
  gateway.viewerOwnerOk.mockResolvedValue(true)
  gateway.viewerOwnerOnlyActions.mockResolvedValue(['saved_credentials.write', 'security_policy.write'])
  gateway.connectionsMint.mockImplementation(async (slug: string) => ({ ok: true, slug, state: 'minting', token: `tok-${slug}` }))
  gateway.connectionsMintState.mockImplementation(async (slug: string) => ({ slug, state: 'minting', token: `tok-${slug}` }))
  gateway.connectionsPremint.mockResolvedValue({ ok: true, preminting: [] })
  gateway.connectionsCancel.mockResolvedValue({ ok: true, dropped: true })
  gateway.connectionsDisconnect.mockResolvedValue({
    ok: true, grantRemoved: true, grantSurviving: [], entryRemoved: true, grantSharedWith: [],
  })
  gateway.connectionsTest.mockResolvedValue({ schema_version: 1, verdict: 'usable', code: 'tools_available', toolCount: 2 })
  gateway.connectionsAppManifests.mockResolvedValue({ schema_version: 1, apps: {} })
  gateway.connectionsOAuthClientSave.mockResolvedValue({ ok: true })
  gateway.connectionsOAuthClientDelete.mockResolvedValue({ ok: true })
  tokens.save.mockResolvedValue({ ok: true })
  tokens.remove.mockResolvedValue({ ok: true })
}

/** What `/api/mcp` and its probe list. */
export function setServers(rows: (McpServer & { policyBlocked?: string })[]): void {
  gateway.mcpServers.mockResolvedValue(rows)
  gateway.mcpProbe.mockResolvedValue(rows)
}

export function setStatus(rows: (Partial<StatusRow> & { slug: string })[]): void {
  gateway.connectionsStatus.mockResolvedValue({
    schema_version: 1,
    connections: rows.map(row => ({ status: 'not_connected', grantPresent: false, ...row })),
  })
}

export function setClients(rows: ClientRow[]): void {
  gateway.connectionsOAuthClients.mockResolvedValue({ schema_version: 1, clients: rows })
}

/** One saved-keys row: nothing saved yet, unless `over` says so. */
export function clientRow(slug: string, over: Partial<ClientRow> = {}): ClientRow {
  return {
    slug,
    confidential: true,
    redirect_uri: `http://127.0.0.1:48101/${slug}/callback`,
    registration_guide: `oauth-app-registration/${slug}.md`,
    client_id: null,
    client_id_source: null,
    client_secret_set: false,
    client_secret_source: null,
    configured: false,
    ...over,
  }
}

export const savedKeys: Partial<ClientRow> = {
  client_id: 'saved-id', client_id_source: 'config', client_secret_set: true, client_secret_source: 'vault', configured: true,
}
