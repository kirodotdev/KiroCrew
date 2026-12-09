import { describe, it, expect, afterEach } from 'vitest'

import type { ChatMessage } from '../types'
import { resolveGatewayNotice } from '../pages/chat/gatewayNotice'
import '../i18n/all'
import { i18next } from '../i18n'

/**
 * The rows naming MCP servers that wait for a client secret or the organization
 * sign-in (`chat_turn/mcp_auth_blocked_notice.py`) draw localized copy keyed on
 * their `meta.notice` token. `servers` is a JSON list the reader's language
 * joins, with the count `more` leaves out; `idp` picks the wording that names the
 * identity provider. The row's English content is only the channel fallback.
 */

const row = (notice: string, args: Record<string, unknown>): ChatMessage =>
  ({
    role: 'notice',
    content: `fallback prose for ${notice}`,
    cls: 'msg msg-warn',
    meta: { kind: 'mcp_client_secret_needed', notice, notice_args: args },
  }) as unknown as ChatMessage

const text = (notice: string, args: Record<string, unknown>): string => {
  const out = resolveGatewayNotice(row(notice, args), [], 0)
  expect(out?.card).toBe('notice')
  return out?.card === 'notice' ? out.text : ''
}

describe('MCP client secret and organization sign-in rows', () => {
  afterEach(async () => { await i18next.changeLanguage('en') })

  it('hedges a refused client, which may be a public one needing no secret', () => {
    const out = resolveGatewayNotice(
      row('mcp_client_secret_needed_single', { servers: '["billing-api"]', more: 0 }),
      [],
      0,
    )
    expect(out).toMatchObject({ card: 'notice', tone: 'warn' })
    expect(out?.card === 'notice' && out.text).toBe(
      "billing-api is not connected: the authorization server refused its OAuth client. For a confidential client, add its secret on the server's row under MCP Servers, then start a new chat. Otherwise, check the client is allowed this sign-in flow.",
    )
  })

  it('tells a client-credentials server plainly that it needs a client secret', () => {
    const out = resolveGatewayNotice(
      row('mcp_client_credentials_secret_needed_single', { servers: '["billing-api"]', more: 0 }),
      [],
      0,
    )
    expect(out).toMatchObject({ card: 'notice', tone: 'warn' })
    expect(out?.card === 'notice' && out.text).toBe(
      "billing-api is not connected. Its OAuth client needs a client secret, and Kiro Crew has none to send. Add it on the server's row under MCP Servers, then start a new chat.",
    )
    expect(text('mcp_client_credentials_secret_needed_several', { servers: '["a","b"]', more: 0 })).toContain('Their OAuth clients need client secrets')
  })

  it('joins several servers and counts the rest', () => {
    const several = text('mcp_client_secret_needed_several', { servers: '["a","b","c","d","e"]', more: 2 })
    expect(several).toContain('These MCP servers are not connected: a, b, c, d, e, and 2 more.')
  })

  it('names the identity provider only when the row carries one', () => {
    const named = text('mcp_organization_sign_in_needed_single', { servers: '["linear"]', more: 0, idp: 'Example SSO' })
    expect(named).toContain("your organization's sign-in (Example SSO)")
    const bare = text('mcp_organization_sign_in_needed_several', { servers: '["linear","aws"]', more: 0, idp: '' })
    expect(bare).toContain("your organization's sign-in, and you are not signed in")
    // The notice's link carries where to go; the copy says what to do after.
    expect(bare).toMatch(/you are not signed in\. Sign in, then start a new chat\.$/)
    expect(bare).not.toContain('under MCP Servers')
    expect(bare).toContain('linear and aws')
  })

  it('reads a malformed server list as no names instead of throwing', () => {
    expect(text('mcp_client_secret_needed_single', { servers: '{not json', more: 0 })).toContain('is not connected: the authorization server refused')
  })

  it('renders in the reader’s language', async () => {
    await i18next.changeLanguage('de')
    const de = text('mcp_organization_sign_in_needed_single', { servers: '["linear"]', more: 0, idp: 'Example SSO' })
    expect(de).toContain('linear (ein MCP-Server, den du hinzugefügt hast) ist nicht verbunden.')
    expect(de).toContain('(Example SSO)')
    expect(de).not.toContain('is not connected')
  })
})
