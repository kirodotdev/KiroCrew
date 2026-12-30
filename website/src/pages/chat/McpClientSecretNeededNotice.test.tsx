import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'

import McpClientSecretNeededNotice, { clientSecretNeededServer, McpOrganizationSignInNeededNotice } from './McpClientSecretNeededNotice'
import { createTranscriptRenderers } from './transcriptRenderers'
import { mergeRenderers } from '../../app-sdk/messageRenderers'
import type { ChatMessage } from '../../types'

const ROW: ChatMessage = {
  role: 'notice',
  content: '⚠ notes (an MCP server you added) cannot connect yet. Its OAuth client needs a client secret.',
  meta: { kind: 'mcp_client_secret_needed', servers: ['my notes', 'other'], more: 0 },
}

function Where() {
  const loc = useLocation()
  return <span data-testid="where">{loc.pathname + loc.search}</span>
}

describe('McpClientSecretNeededNotice', () => {
  it('reads the first named server off the row meta', () => {
    expect(clientSecretNeededServer(ROW)).toBe('my notes')
    expect(clientSecretNeededServer({ ...ROW, meta: { kind: 'mcp_client_secret_needed', servers: [] } })).toBeNull()
    expect(clientSecretNeededServer({ ...ROW, meta: { kind: 'mcp_sign_in_needed', servers: ['x'] } })).toBeNull()
  })

  it('links to that server row on the MCP Servers page', () => {
    render(
      <MemoryRouter initialEntries={['/chat']}>
        <Routes>
          <Route path="/chat" element={<McpClientSecretNeededNotice content={ROW.content} server="my notes" />} />
          <Route path="/capabilities" element={<Where />} />
        </Routes>
      </MemoryRouter>,
    )
    fireEvent.click(screen.getByTestId('mcp-client-secret-open'))
    expect(screen.getByTestId('where').textContent).toBe('/capabilities?tab=mcp-servers&server=my%20notes')
  })

  it('draws the copy alone in a host with no router', () => {
    render(<McpClientSecretNeededNotice content={ROW.content} server="my notes" />)
    expect(screen.queryByTestId('mcp-client-secret-open')).toBeNull()
    expect(screen.getByTestId('notice-card-text').textContent).toContain('needs a client secret')
  })

  it('is the renderer that claims the row in the dashboard transcript', () => {
    const renderers = mergeRenderers(createTranscriptRenderers({}))
    const claimed = renderers.find(r => r.roles.includes('notice') && (r.match ? r.match(ROW) : true))
    expect(claimed?.id).toBe('mcp_client_secret_needed')
  })
})

const ORG_ROW: ChatMessage = {
  role: 'notice',
  content: "⚠ notes (an MCP server you added) is not connected. It uses your organization's sign-in, and you are not signed in.",
  meta: { kind: 'mcp_organization_sign_in_needed', servers: ['notes'], more: 0 },
}

describe('McpOrganizationSignInNeededNotice', () => {
  it('links to the organization sign-in row of MCP Servers', () => {
    render(
      <MemoryRouter initialEntries={['/chat']}>
        <Routes>
          <Route path="/chat" element={<McpOrganizationSignInNeededNotice content={ORG_ROW.content} />} />
          <Route path="/capabilities" element={<Where />} />
        </Routes>
      </MemoryRouter>,
    )
    fireEvent.click(screen.getByTestId('mcp-org-sign-in-open'))
    expect(screen.getByTestId('where').textContent).toBe('/capabilities?tab=mcp-servers')
  })

  it('still says where to sign in, in a host with no router', () => {
    // The copy names no place, so an embedded chat keeps the link, as a plain anchor.
    render(<McpOrganizationSignInNeededNotice content={ORG_ROW.content} />)
    const link = screen.getByTestId('mcp-org-sign-in-open')
    expect(link).toHaveAttribute('href', '/capabilities?tab=mcp-servers')
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  })

  it('is the renderer that claims the row in the dashboard transcript', () => {
    const renderers = mergeRenderers(createTranscriptRenderers({}))
    const claimed = renderers.find(r => r.roles.includes('notice') && (r.match ? r.match(ORG_ROW) : true))
    expect(claimed?.id).toBe('mcp_organization_sign_in_needed')
  })
})
