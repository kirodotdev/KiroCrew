// The MCP Servers list unmounts whenever the reader leaves Customize for a chat.
// What they narrowed (the filter) and opened (a server's details) is kept for the
// browser session, so the return lands on the same view. The api module is the
// only outside seam; every call resolves a fixed two-server answer.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, within, waitFor } from '@testing-library/react'
import type { McpServer } from '../types'

const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  kirocrewConfig: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

import { closeDetails, findRow, listedServers, openDetails, queryRow, renderMcpTab, rowOf } from './McpTabTestUtils'

const VIEW_KEY = 'kirocrew:mcp-servers-list-view'

const server = (name: string): McpServer => ({
  name, command: `${name}-cmd`, status: 'ok', source: 'kirocrew', enabled: true, tools: [`${name}_search`],
})

const renderTab = (entry = '/capabilities?tab=mcp-servers') => renderMcpTab({ entry })

const filterBox = () => screen.getByPlaceholderText('Filter servers or tools…') as HTMLInputElement
const openServer = () => screen.queryByRole('complementary')

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpServers.mockResolvedValue([server('alpha'), server('beta')])
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({})
})

describe('McpTab list view across a leave and return', () => {
  it('keeps the server filter', async () => {
    const first = renderTab()
    await findRow('beta')
    fireEvent.change(filterBox(), { target: { value: 'alp' } })
    expect(queryRow('beta')).toBeNull()
    first.unmount()

    renderTab()
    await findRow('alpha')
    expect(filterBox().value).toBe('alp')
    expect(queryRow('beta')).toBeNull()
  })

  it('lists the row a link names whatever the filter, and keeps the saved filter', async () => {
    const first = renderTab()
    await findRow('beta')
    fireEvent.change(filterBox(), { target: { value: 'alp' } })
    first.unmount()
    const linked = renderTab('/capabilities?tab=mcp-servers&server=beta')
    await findRow('beta')
    expect(await screen.findByRole('complementary', { name: 'Details of beta' })).toBeInTheDocument()
    expect(filterBox().value).toBe('alp')
    linked.unmount()
    renderTab()
    await findRow('alpha')
    expect(filterBox().value).toBe('alp')
    expect(queryRow('beta')).toBeNull()
  })

  it('keeps a row with a typed, unsaved client secret listed when the filter would hide it', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server('alpha'),
      { ...server('beta'), url: 'https://beta.example.com/mcp', clientId: 'c', clientSecret: 'none', clientSecretTarget: 't' },
    ])
    renderTab()
    fireEvent.click(within(await openDetails('beta')).getByRole('button', { name: 'Add' }))
    fireEvent.change(screen.getByTestId('mcp-client-secret-input'), { target: { value: 'typed-placeholder' } })
    fireEvent.change(filterBox(), { target: { value: 'alp' } })
    expect(queryRow('beta')).toBeInTheDocument()
    expect(screen.getByTestId('mcp-client-secret-input')).toHaveValue('typed-placeholder')
  })

  it('keeps an opened server open', async () => {
    const first = renderTab()
    expect(await openDetails('alpha')).toHaveTextContent('alpha_search')
    first.unmount()

    renderTab()
    expect(await screen.findByRole('complementary', { name: 'Details of alpha' })).toHaveTextContent('alpha_search')
    expect(screen.queryByText('beta_search')).toBeNull()
  })

  it('keeps a closed server closed', async () => {
    const first = renderTab()
    await openDetails('alpha')
    await closeDetails()
    first.unmount()

    renderTab()
    await findRow('alpha')
    expect(openServer()).toBeNull()
  })

  it('opens one server at a time beside the list, and a second press on its row closes it', async () => {
    renderTab()
    await findRow('alpha')
    const opener = (name: string) => within(rowOf(name)).getByRole('button', { name: `Details of ${name}` })
    expect(opener('alpha')).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(opener('alpha'))
    expect(await screen.findByRole('complementary', { name: 'Details of alpha' })).toHaveTextContent('alpha_search')
    expect(opener('alpha')).toHaveAttribute('aria-expanded', 'true')
    // The list stays in view, and the details are no part of the row.
    expect(listedServers()).toEqual(['alpha', 'beta'])
    expect(rowOf('alpha')).not.toHaveTextContent('alpha_search')

    fireEvent.click(opener('beta'))
    expect(await screen.findByRole('complementary', { name: 'Details of beta' })).toHaveTextContent('beta_search')
    expect(opener('alpha')).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('alpha_search')).toBeNull()

    fireEvent.click(opener('beta'))
    await waitFor(() => expect(openServer()).toBeNull())
    expect(opener('beta')).toHaveAttribute('aria-expanded', 'false')
  })

  it.each([
    ['text it cannot read', '{not json'],
    // Saved by the page that opened tool lists in place: `open` was a list of names.
    ['the shape an older page saved', JSON.stringify({ q: '', open: ['alpha'] })],
  ])('opens on the whole list when the saved view is %s', async (_what, saved) => {
    sessionStorage.setItem(VIEW_KEY, saved)
    renderTab()
    await findRow('beta')
    expect(filterBox().value).toBe('')
    expect(openServer()).toBeNull()
  })
})
