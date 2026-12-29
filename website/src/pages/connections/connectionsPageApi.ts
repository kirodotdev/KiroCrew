/**
 * What the Connections page reads and writes beside the shared `api` client: the
 * access-token way to sign in, and the fields the gateway adds to the rows the
 * page already reads. A gateway that predates a field sends none, and the page
 * then behaves as it does without it.
 */
import { apiTransport } from '../../api/apiTransport'
import type { ConnectionOAuthClient, ConnectionStatus } from '../../api/client'
import type { McpServer } from '../../types'

export interface ConnectionStatusRow extends ConnectionStatus {
  /** How this connection signs in: the provider's consent page, or a pasted token. */
  authKind?: 'oauth' | 'token'
  /** The provider also takes an access token the user creates there. */
  accessTokenSupported?: boolean
}

/** An `/api/mcp` row, with the policy reason that keeps the server out of chats. */
export type ConnectionServerRow = McpServer & { policyBlocked?: string }

/** `source: 'registry'` marks Kiro Crew's own app: nothing to set up. */
export type ConnectionClientRow = ConnectionOAuthClient & { source?: string }

export function usesBuiltInApp(client: ConnectionClientRow | undefined): boolean {
  return client?.source === 'registry' || client?.client_id_source === 'registry'
}

const tokenPath = (slug: string) => `/api/connections/${encodeURIComponent(slug)}/access-token`

/** The gateway checks the token with the provider before it saves it, and writes
 *  the connection's entry with it. The token goes in the body only, and no answer
 *  ever carries it back. Disconnect is what forgets it. */
export const saveAccessToken = (slug: string, token: string) =>
  apiTransport.post(tokenPath(slug), { token }).then(apiTransport.j) as Promise<{ ok: boolean; agent_spec_rewritten?: boolean; gateway_restart_required?: boolean }>
