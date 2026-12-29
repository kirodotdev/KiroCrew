/** The sources Browse looks in: list, turn on and off, add, change, remove (`McpSourcesDialog`). */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ApiError } from '../api/apiError'
import { api } from '../api/client'
import McpSourcesDialog from '../pages/overview/McpSourcesDialog'
import type { McpSource } from '../types'

vi.mock('../api/client', () => ({ api: { mcpSourceAdd: vi.fn(), mcpSourceUpdate: vi.fn(), mcpSourceRemove: vi.fn(), viewerOwnerOk: vi.fn(), viewerOwnerOnlyActions: vi.fn() } }))
const mocked = vi.mocked(api)

const source = (id: string, over: Partial<McpSource> = {}): McpSource => ({
  id, name: id, url: `https://${id}.example/v0`, kind: 'registry', enabled: true, editable: false, removable: false,
  keyRequired: false, keySet: false, status: 'ok', message: '', ...over,
} as McpSource)

let invalidated: unknown[] = []
function show(sources: McpSource[]) {
  const client = new QueryClient()
  invalidated = []
  vi.spyOn(client, 'invalidateQueries').mockImplementation(async f => { invalidated.push(f?.queryKey?.[0]) })
  render(<QueryClientProvider client={client}><MemoryRouter><McpSourcesDialog open sources={sources} loading={false} error={null} onClose={vi.fn()} /></MemoryRouter></QueryClientProvider>)
}
const row = (id: string) => within(screen.getAllByTestId('mcp-source').find(el => el.dataset.source === id)!)
const menu = async (id: string, item: string) => {
  await userEvent.click(await row(id).findByRole('button', { name: `More for ${id}` }))
  await userEvent.click(await screen.findByRole('menuitem', { name: item }))
}

beforeEach(() => {
  vi.resetAllMocks()
  mocked.viewerOwnerOk.mockResolvedValue(true)
  mocked.viewerOwnerOnlyActions.mockResolvedValue(['saved_credentials.write'])
  for (const f of [mocked.mcpSourceAdd, mocked.mcpSourceUpdate, mocked.mcpSourceRemove]) f.mockResolvedValue({ ok: true } as never)
})

describe('McpSourcesDialog', () => {
  it('turns a source off, and Browse looks again', async () => {
    show([source('official')])
    await waitFor(() => expect(row('official').getByRole('switch', { name: 'Use official' })).not.toHaveAttribute('aria-disabled'))
    await userEvent.click(row('official').getByRole('switch', { name: 'Use official' }))
    expect(mocked.mcpSourceUpdate).toHaveBeenCalledWith('official', { enabled: false })
    await waitFor(() => expect(invalidated).toEqual(expect.arrayContaining(['mcp-sources', 'mcp-discover'])))
  })

  it('lets a teammate read the sources and change none', async () => {
    mocked.viewerOwnerOk.mockResolvedValue(false)
    show([source('official'), source('team', { editable: true, removable: true }), source('pulse', { status: 'needs_key' })])
    expect(await screen.findByTestId('owner-only-notice')).toBeVisible()
    expect(row('official').getByRole('switch', { name: 'Use official' })).toHaveAttribute('aria-disabled', 'true')
    expect(row('team').queryByRole('button', { name: 'More for team' })).toBeNull()
    expect(row('pulse').queryByRole('button', { name: 'Add key' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Add source' })).toBeNull()
  })

  it('adds a source from an address alone, named by its host', async () => {
    show([])
    await userEvent.click(await screen.findByRole('button', { name: 'Add source' }))
    await userEvent.type(screen.getByLabelText('Registry address'), 'registry.acme.example/v0')
    await userEvent.click(screen.getByRole('button', { name: 'Add' }))
    expect(mocked.mcpSourceAdd).toHaveBeenCalledWith({ name: 'registry.acme.example', url: 'https://registry.acme.example/v0' })
    await waitFor(() => expect(screen.queryByTestId('mcp-source-form')).toBeNull())
  })

  it('sends a typed key, and never shows a saved one', async () => {
    show([source('team', { editable: true, removable: true, keySet: true })])
    await menu('team', 'Edit')
    const key = screen.getByLabelText('Access key (optional)')
    expect(key).toHaveValue('')
    expect(key).toHaveAttribute('type', 'password')
    await userEvent.type(screen.getByLabelText('Name'), '2')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(mocked.mcpSourceUpdate).toHaveBeenLastCalledWith('team', { name: 'team2', url: 'https://team.example/v0' })
  })

  it('asks a built-in source only for its key, and turns it on with it', async () => {
    show([source('pulse', { status: 'needs_key', keyRequired: true, enabled: false })])
    expect(row('pulse').queryByRole('switch')).toBeNull()
    await userEvent.click(await row('pulse').findByRole('button', { name: 'Add key' }))
    expect(screen.queryByLabelText('Registry address')).toBeNull()
    await userEvent.type(screen.getByLabelText('Access key for pulse'), 'k1')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(mocked.mcpSourceUpdate).toHaveBeenCalledWith('pulse', { key: 'k1', enabled: true })
  })

  it('keeps the switch of a source that is on and refused its key', async () => {
    show([source('pulse', { status: 'needs_key', keyRequired: true, enabled: true })])
    await waitFor(() => expect(row('pulse').getByRole('switch', { name: 'Use pulse' })).not.toHaveAttribute('aria-disabled'))
    await userEvent.click(row('pulse').getByRole('switch', { name: 'Use pulse' }))
    expect(mocked.mcpSourceUpdate).toHaveBeenCalledWith('pulse', { enabled: false })
  })

  // Three controls on one row are one too many, so the switch goes into the menu.
  it('turns a source off from its menu while Add key has its place', async () => {
    show([source('team', { status: 'needs_key', editable: true, removable: true })])
    await row('team').findByRole('button', { name: 'Add key' })
    expect(row('team').getAllByRole('button')).toHaveLength(2)
    expect(row('team').queryByRole('switch')).toBeNull()
    await menu('team', 'Turn off')
    expect(mocked.mcpSourceUpdate).toHaveBeenCalledWith('team', { enabled: false })
  })

  it('opens no other form and does not close while one is being filled in', async () => {
    show([source('team', { editable: true, removable: true }), source('pulse', { status: 'needs_key', keyRequired: true })])
    await userEvent.click(await row('pulse').findByRole('button', { name: 'Add key' }))
    await userEvent.type(screen.getByLabelText('Access key for pulse'), 'k1')
    expect(row('pulse').getByRole('button', { name: 'Add key' })).toBeDisabled()
    expect(row('team').getByRole('button', { name: 'More for team' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Done' })).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('button', { name: 'Done' })).toBeEnabled()
    expect(row('team').getByRole('button', { name: 'More for team' })).toBeEnabled()
  })

  it('removes only a source someone added', async () => {
    show([source('official'), source('team', { editable: true, removable: true })])
    expect(row('official').queryByRole('button', { name: 'More for official' })).toBeNull()
    await menu('team', 'Remove')
    expect(mocked.mcpSourceRemove).toHaveBeenCalledWith('team')
  })

  it('says a source is not allowed or did not answer', async () => {
    show([source('barred', { status: 'blocked' }), source('down', { status: 'unreachable', message: 'timed out' })])
    await waitFor(() => expect(row('barred').getByText('Your organization does not allow this source.')).toBeVisible())
    expect(row('barred').queryByRole('switch')).toBeNull()
    expect(row('down').getByTestId('mcp-source-row-error')).toHaveTextContent('timed out')
    expect(row('down').getByText('down.example')).toBeVisible()
    expect(row('barred').queryByTestId('mcp-source-row-error')).toBeNull()
  })

  it('hands a source that did not answer to a chat, but not over a form being filled in', async () => {
    show([source('down', { status: 'unreachable', message: 'timed out' })])
    const ask = () => within(row('down').getByTestId('mcp-source-row-error')).queryByRole('button', { name: /Ask/ })
    expect(ask()).toBeInTheDocument()
    await userEvent.click(await screen.findByRole('button', { name: 'Add source' }))
    expect(ask()).toBeNull()
  })

  it('takes no edit while the source is being saved', async () => {
    let answer = (_: unknown) => {}
    mocked.mcpSourceAdd.mockReturnValueOnce(new Promise(resolve => { answer = resolve }) as never)
    show([])
    await userEvent.click(await screen.findByRole('button', { name: 'Add source' }))
    const address = screen.getByLabelText('Registry address')
    await userEvent.type(address, 'https://r.example{Enter}')
    await waitFor(() => expect(address).toHaveAttribute('readonly'))
    await userEvent.type(address, '/v2')
    expect(address).toHaveValue('https://r.example')
    answer({ ok: true })
    await waitFor(() => expect(screen.queryByTestId('mcp-source-form')).toBeNull())
  })

  it.each([
    ['invalid_url', 'Use an address that starts with https://.'],
    ['url_has_query', 'Leave out the part of the address after ? or #.'],
    ['url_has_credentials', 'Take the key out of the address and put it in the access key field.'],
    ['duplicate', 'This source is already in the list.'],
    ['name_taken', 'Another source already has this name.'],
    ['unreachable', 'This address did not answer.'],
    ['not_a_registry', 'This address is not an MCP registry.'],
    ['needs_key', 'This source needs an access key, or refused this one.'],
    ['blocked_by_policy', 'Your organization does not allow this source. Ask your admin to allow it.'],
  ])('says %s in plain words and keeps what was typed', async (code, words) => {
    mocked.mcpSourceAdd.mockRejectedValueOnce(new ApiError(400, 'x', JSON.stringify({ error: 'x', code })))
    show([])
    await userEvent.click(await screen.findByRole('button', { name: 'Add source' }))
    await userEvent.type(screen.getByLabelText('Registry address'), 'https://r.example')
    await userEvent.click(screen.getByRole('button', { name: 'Add' }))
    expect(await screen.findByTestId('mcp-source-error')).toHaveTextContent(words)
    expect(screen.getByLabelText('Registry address')).toHaveValue('https://r.example')
  })
})
