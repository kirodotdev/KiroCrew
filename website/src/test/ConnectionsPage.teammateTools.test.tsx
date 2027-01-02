// A connection's tools as a Shared Crew teammate sees them. A tool grant is a
// teammate's, as the owner's (no owner-only row covers it), so Always allow is offered
// even while the teammate's owner-only list holds the Settings security writes. A list
// another file owns (`set_elsewhere`) stays locked for everyone.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

vi.mock('../api/client', async () => (await import('./ConnectionsPage.apiMock')).clientModule)

import { CONNECTION_PROVIDERS } from '../pages/connections/registry'
import { gateway, setGatewayDefaults, setServers, setStatus } from './ConnectionsPage.apiMock'
import { card, mount, openPanel, server } from './ConnectionsPage.coverageTestUtils'

const GITHUB = CONNECTION_PROVIDERS.find(provider => provider.slug === 'github')!
const toolSelect = (panel: HTMLElement, tool: string) =>
  within(panel).getByRole('combobox', { name: new RegExp(tool) }) as HTMLSelectElement
const optionOf = (select: HTMLSelectElement, value: string) =>
  select.querySelector(`option[value="${value}"]`) as HTMLOptionElement

beforeEach(() => {
  vi.resetAllMocks()
  setGatewayDefaults()
  // A teammate: the owner-only list still holds the Settings security writes.
  gateway.viewerOwnerOk.mockResolvedValue(false)
  setServers([server({ name: 'github', url: GITHUB.mcp_url, tools: ['create_issue', 'search'] })])
  setStatus([{ slug: 'github', status: 'connected', grantPresent: true }])
})

async function openTools() {
  mount()
  await waitFor(() => expect(within(card('github')).getByTestId('connection-status')).toHaveTextContent('Connected'))
  const panel = await openPanel('github')
  await waitFor(() => expect(optionOf(toolSelect(panel, 'create_issue'), 'always')).not.toBeDisabled())
  return panel
}

describe('a connection\'s tools for a teammate', () => {
  it('offers Always allow and writes the grant, with no owner-only line', async () => {
    const panel = await openTools()
    expect(within(panel).queryByText(/owner/i)).toBeNull()
    fireEvent.change(toolSelect(panel, 'create_issue'), { target: { value: 'always' } })
    await waitFor(() => expect(gateway.mcpToolGrantSet).toHaveBeenCalledWith('@github/create_issue', true))
  })

  it('lets a teammate take a grant back', async () => {
    gateway.mcpToolGrants.mockResolvedValue({ grants: [{ ref: '@github/search' }], refusal: '' })
    const panel = await openTools()
    const select = toolSelect(panel, 'search')
    await waitFor(() => expect(select).toHaveValue('always'))
    expect(optionOf(select, 'ask')).not.toBeDisabled()
    fireEvent.change(select, { target: { value: 'ask' } })
    await waitFor(() => expect(gateway.mcpToolGrantSet).toHaveBeenCalledWith('@github/search', false))
  })

  it('keeps a list another file owns locked', async () => {
    gateway.mcpToolGrants.mockResolvedValue({ grants: [{ ref: '@github/search' }], refusal: 'set_elsewhere' })
    mount()
    const panel = await openPanel('github')
    const select = toolSelect(panel, 'search')
    await waitFor(() => expect(select).toHaveValue('always'))
    expect(optionOf(select, 'ask')).toBeDisabled()
    expect(screen.queryByText(/owner only/i)).toBeNull()
  })
})
