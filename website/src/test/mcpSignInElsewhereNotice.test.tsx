import { afterEach, describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'

import type { ChatMessage } from '../types'
import { resolveGatewayNotice } from '../pages/chat/gatewayNotice'
import { renderMcpOAuthMessage } from '../pages/chat/McpOAuthBanner'
import '../i18n/all'
import { i18next } from '../i18n'

/**
 * Chats that share one engine share its MCP sign-ins
 * (`dashboard/mcp_sign_in_elsewhere_fabric.py`): a chat that waits for a sign-in
 * another chat shows names that chat, and a card whose engine takes no new sign-in
 * says to start a new chat.
 */
const row = (notice: string): ChatMessage => ({
  role: 'notice',
  content: `fallback prose for ${notice}`,
  cls: 'msg msg-warn',
  ts: '1',
  meta: { kind: 'mcp_sign_in_elsewhere', notice, notice_args: { server: 'jira', chat: 'Release {{notes}}', other: 'figma' } },
})

const text = (notice: string) => {
  const out = resolveGatewayNotice(row(notice), [], 0)
  expect(out).toMatchObject({ card: 'notice', tone: 'warn' })
  return out?.card === 'notice' ? out.text : ''
}

describe('the rows naming a sign-in in another chat', () => {
  afterEach(async () => { await i18next.changeLanguage('en') })

  it('names the server and the chat to go to, with the title as stored', () => {
    expect(text('mcp_sign_in_elsewhere')).toBe(
      'jira needs a sign-in, and its sign-in card is in the chat “Release {{notes}}”. Calls to jira from this chat wait until that sign-in is done.',
    )
    expect(text('mcp_sign_in_in_line')).toBe(
      'The sign-in to jira starts by itself after the sign-in to figma in the chat “Release {{notes}}” ends.',
    )
    expect(text('mcp_sign_in_unnamed')).toBe(
      'jira needs a sign-in, and its sign-in card is in another chat. Calls to jira from this chat wait until that sign-in is done.',
    )
    expect(text('mcp_sign_in_queued')).toBe(
      "The sign-in to jira starts by itself once another MCP server's sign-in or reconnect ends.",
    )
    expect(text('mcp_sign_in_worker')).toBe('The worker chat “Release {{notes}}” needs a sign-in to jira. Open that chat to sign in.')
  })

  it('reads in the reader’s language', async () => {
    await i18next.changeLanguage('zh-CN')
    expect(text('mcp_sign_in_worker')).toContain('需要登录 jira')
  })
})

describe('a failed sign-in card', () => {
  const card = (extra: Record<string, unknown>): ChatMessage => ({
    role: 'mcp_oauth', content: '', ts: '1', meta: { server_name: 'jira', failed: true, error: 'sign-in did not finish', ...extra },
  })

  it('says to start a new chat when only a new chat can sign in', () => {
    render(<>{renderMcpOAuthMessage(card({ new_chat: true }), false, false)}</>)
    expect(screen.getByText('Start a new chat to sign in again. This sign-in did not finish.')).toBeInTheDocument()
    expect(screen.queryByText(/MCP Servers/)).toBeNull()
  })

  it('keeps its error otherwise', () => {
    render(<>{renderMcpOAuthMessage(card({}), false, false)}</>)
    expect(screen.getByText(/authentication failed: sign-in did not finish/i)).toBeInTheDocument()
    expect(screen.queryByText(/Start a new chat/)).toBeNull()
  })
})
