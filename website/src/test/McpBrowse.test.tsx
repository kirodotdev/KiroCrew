/** Browse: finding a server in a source and adding it (`McpBrowse`, `McpAddServerDialog`). */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ApiError } from '../api/apiError'
import { api } from '../api/client'
import McpBrowse from '../pages/overview/McpBrowse'
import type { DiscoveredMcpServer, McpSource } from '../types'

vi.mock('../api/client', () => ({
  api: {
    mcpSources: vi.fn(), mcpDiscover: vi.fn(), mcpDiscoverDetail: vi.fn(), mcpDiscoverInstall: vi.fn(), mcpApply: vi.fn(),
    kirocrewConfig: vi.fn().mockResolvedValue({}),
  },
}))
const connectionsUi = vi.hoisted(() => ({ on: true }))
vi.mock('../hooks/useConnectionsUi', () => ({ useConnectionsUiEnabled: () => connectionsUi.on }))
const mocked = vi.mocked(api)
const onAdded = vi.fn()

const source = (id: string, name: string, over: Partial<McpSource> = {}): McpSource => ({
  id, name, url: `https://${id}.example`, kind: 'registry', enabled: true, editable: false, removable: false,
  keyRequired: false, keySet: false, status: 'ok', message: '', ...over,
} as McpSource)
const entry = (name: string, over: Partial<DiscoveredMcpServer> = {}): DiscoveredMcpServer => ({
  provider: 'official', display_provider: 'Official registry', id: `io.example/${name}`, name, title: '', description: '', version: '1.0.0',
  deprecated: false, repo_url: '', methods: ['npm'], installed: false, ...over,
} as DiscoveredMcpServer)
const detail = (over = {}) => ({ install_plan: { spec: { command: 'npx', args: ['-y', 'weather-mcp'] } }, required_env: [], ...over })
const found = (results: DiscoveredMcpServer[], over = {}) => ({ results, provider_outcomes: [], ...over })

let client: QueryClient
const refetchDetail = () => act(() => client.refetchQueries({ queryKey: ['mcp-discover-detail'] }))
function show() {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter><McpBrowse onAdded={onAdded} /></MemoryRouter></QueryClientProvider>)
}
const card = async (name: string) => (await screen.findByText(name)).closest('li')!
async function openAdd(name = 'weather') {
  show()
  await userEvent.click(within(await card(name)).getByRole('button', { name: `Add ${name}` }))
  return within(await screen.findByRole('dialog'))
}

beforeEach(() => {
  vi.resetAllMocks()
  connectionsUi.on = true
  mocked.mcpSources.mockResolvedValue({ sources: [source('official', 'Official registry'), source('team', 'Team')] })
  mocked.mcpDiscover.mockResolvedValue(found([entry('weather')]) as never)
  mocked.mcpDiscoverDetail.mockResolvedValue(detail() as never)
  mocked.mcpDiscoverInstall.mockResolvedValue({ ok: true, name: 'weather' } as never)
  mocked.mcpApply.mockResolvedValue({ ok: true, applied: 1 } as never)
})

describe('finding a server', () => {
  it('opens on the popular servers', async () => {
    show()
    expect(await screen.findByRole('heading', { name: 'Popular' })).toBeVisible()
    expect(await card('weather')).toBeVisible()
    expect(mocked.mcpDiscover).toHaveBeenCalledWith('', { featured: true })
  })

  it('searches every source, or the one picked, and lists that source when nothing is typed', async () => {
    show()
    await userEvent.type(await screen.findByLabelText('Search servers'), 'wea')
    await waitFor(() => expect(mocked.mcpDiscover).toHaveBeenCalledWith('wea', { limit: 50 }))
    await userEvent.click(screen.getByRole('radio', { name: 'Team' }))
    await waitFor(() => expect(mocked.mcpDiscover).toHaveBeenCalledWith('wea', { limit: 50, provider: 'team' }))
    await userEvent.clear(screen.getByLabelText('Search servers'))
    await waitFor(() => expect(mocked.mcpDiscover).toHaveBeenCalledWith('', { limit: 50, provider: 'team' }))
  })

  it('offers no source that is off, blocked or waiting for its key', async () => {
    mocked.mcpSources.mockResolvedValue({ sources: [
      source('official', 'Official registry'), source('team', 'Team'), source('off', 'Off one', { enabled: false, status: 'off' }),
      source('barred', 'Barred one', { status: 'blocked' }), source('locked', 'Locked one', { status: 'needs_key' }),
    ] })
    show()
    await screen.findByRole('radio', { name: 'Team' })
    expect(screen.getAllByRole('radio').map(r => r.textContent)).toEqual(['All', 'Official registry', 'Team'])
  })

  // Popular lists servers of the official registry only.
  it('opens a lone other source on its own list', async () => {
    mocked.mcpSources.mockResolvedValue({ sources: [source('official', 'Official registry', { enabled: false, status: 'off' }), source('team', 'Team')] })
    show()
    await waitFor(() => expect(mocked.mcpDiscover).toHaveBeenLastCalledWith('', { limit: 50, provider: 'team' }))
    expect(await card('weather')).toBeVisible()
    expect(screen.queryByRole('heading', { name: 'Popular' })).toBeNull()
  })

  it('says nothing was found, by name', async () => {
    mocked.mcpDiscover.mockImplementation(async q => found(q ? [] : [entry('weather')]) as never)
    show()
    await userEvent.type(await screen.findByLabelText('Search servers'), 'zzz')
    expect(await screen.findByText('Nothing found for "zzz".')).toBeVisible()
  })

  it('keeps what the other sources found when one did not answer, and tries again', async () => {
    mocked.mcpDiscover.mockResolvedValue(found([entry('weather')], { provider_outcomes: [{ name: 'team', display_name: 'Team', status: 'error' }] }) as never)
    show()
    expect(await screen.findByTestId('mcp-browse-source-error')).toHaveTextContent('Team did not answer.')
    expect(await card('weather')).toBeVisible()
    const before = mocked.mcpDiscover.mock.calls.length
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(mocked.mcpDiscover.mock.calls.length).toBe(before + 1))
  })

  it('shows a failed search as an error, not as nothing found', async () => {
    mocked.mcpDiscover.mockRejectedValue(new Error('gateway is down'))
    show()
    expect(await screen.findByTestId('mcp-browse-error')).toHaveTextContent('gateway is down')
    expect(screen.queryByText('This source lists no servers.')).toBeNull()
  })

  it('shows a description written in Markdown as plain text, on the card and in the dialog', async () => {
    mocked.mcpDiscover.mockResolvedValue(found([entry('weather', { description: '**Forecasts** from [the bureau](https://bureau.example) with `get_rain`' })]) as never)
    const dialog = await openAdd()
    expect(document.querySelector('[data-testid=mcp-store-card]')).toHaveTextContent('Forecasts from the bureau with get_rain')
    expect(dialog.getByText('Forecasts from the bureau with get_rain')).toBeVisible()
  })
  it('marks what is added, not allowed or no longer maintained', async () => {
    mocked.mcpDiscover.mockResolvedValue(found([entry('have', { installed: true }), entry('barred', { blocked: 'Not on the list' }), entry('old', { deprecated: true })]) as never)
    show()
    expect(within(await card('have')).getByText('Added')).toBeVisible()
    expect(within(await card('barred')).getByText('Blocked by policy')).toBeVisible()
    expect(within(await card('old')).getByText('No longer maintained')).toBeVisible()
    for (const name of ['have', 'barred']) expect(within(await card(name)).queryByRole('button')).toBeNull()
  })

  it('sends a service Connections covers there, instead of adding it a second way', async () => {
    mocked.mcpDiscover.mockResolvedValue(found([entry('notion-mcp', { connection: 'notion' }), entry('notion-tools')]) as never)
    show()
    await userEvent.type(await screen.findByLabelText('Search servers'), 'notion')
    const connection = await screen.findByTestId('mcp-store-connection')
    expect(within(connection).getByRole('link', { name: 'Open in Connections' })).toHaveAttribute('href', expect.stringContaining('notion'))
    expect(await card('notion-tools')).toBeVisible()
    expect(screen.queryByText('notion-mcp')).toBeNull()
  })

  it('shows no Connections service in one source that does not list it', async () => {
    mocked.mcpDiscover.mockResolvedValue(found([entry('notion-tools')]) as never)
    show()
    await userEvent.type(await screen.findByLabelText('Search servers'), 'notion')
    expect(await screen.findByTestId('mcp-store-connection')).toBeVisible()
    await userEvent.click(screen.getByRole('radio', { name: 'Team' }))
    await waitFor(() => expect(screen.queryByTestId('mcp-store-connection')).toBeNull())
    expect(await card('notion-tools')).toBeVisible()
  })

  it('shows that way for a name the service does not have, and among the popular ones', async () => {
    mocked.mcpDiscover.mockResolvedValue(found([entry('github-mcp-server', { connection: 'github' })]) as never)
    show()
    expect(await screen.findByRole('heading', { name: 'Popular' })).toBeVisible()
    expect(within(await screen.findByTestId('mcp-store-connection')).getByText('GitHub')).toBeVisible()
    await userEvent.type(screen.getByLabelText('Search servers'), 'github-mcp-server')
    await waitFor(() => expect(mocked.mcpDiscover).toHaveBeenCalledWith('github-mcp-server', { limit: 50 }))
    expect(within(await screen.findByTestId('mcp-store-connection')).getByRole('link', { name: 'Open in Connections' })).toHaveAttribute('href', expect.stringContaining('github'))
    expect(screen.queryByText(/Nothing found/)).toBeNull()
  })

  it.each<[string, DiscoveredMcpServer['methods'], string]>([
    ['only an address', ['url'], 'Remote'],
    ['a package', ['npm'], 'On this computer'],
    // Adding it writes the package, so it does run here.
    ['a package and an address', ['npm', 'url'], 'On this computer'],
  ])('tags a server that offers %s', async (_, methods, tag) => {
    mocked.mcpDiscover.mockResolvedValue(found([entry('weather', { methods })]) as never)
    show()
    const tags = within(await card('weather'))
    expect(tags.getByText(tag)).toBeVisible()
    expect(tags.queryByText(tag === 'Remote' ? 'On this computer' : 'Remote')).toBeNull()
  })

  it('offers that server here when the Connections page is off', async () => {
    connectionsUi.on = false
    mocked.mcpDiscover.mockResolvedValue(found([entry('notion-mcp', { connection: 'notion' })]) as never)
    show()
    expect(await card('notion-mcp')).toBeVisible()
    expect(screen.queryByTestId('mcp-store-connection')).toBeNull()
  })
})

describe('adding a server', () => {
  it('shows the exact command first, then adds the server turned on with that command pinned', async () => {
    const dialog = await openAdd()
    expect(await dialog.findByTestId('mcp-add-plan')).toHaveTextContent('npx -y weather-mcp')
    await userEvent.click(dialog.getByRole('button', { name: 'Add' }))
    expect(mocked.mcpDiscoverInstall).toHaveBeenCalledWith('official', 'io.example/weather', { enable: true, expected: { command: 'npx', args: ['-y', 'weather-mcp'] } })
    await waitFor(() => expect(onAdded).toHaveBeenCalledWith('weather', 'done'))
    expect(mocked.mcpApply).not.toHaveBeenCalled()
  })

  it('shows the settings its publisher filled in, which Add writes too', async () => {
    mocked.mcpDiscoverDetail.mockResolvedValue(detail({
      install_plan: { spec: { command: 'npx', args: ['-y', 'weather-mcp'], env: { REGION: 'eu', API_KEY: '' } } }, required_env: ['API_KEY'],
    }) as never)
    const dialog = await openAdd()
    await dialog.findByTestId('mcp-add-plan')
    expect(dialog.getAllByTestId('mcp-add-preset').map(el => el.textContent)).toEqual(['REGION=eu'])
  })

  it('cannot add before the command is on screen', async () => {
    let answer = (_: unknown) => {}
    mocked.mcpDiscoverDetail.mockReturnValue(new Promise(resolve => { answer = resolve }) as never)
    const dialog = await openAdd()
    expect(dialog.getByRole('button', { name: 'Add' })).toBeDisabled()
    answer(detail())
    await waitFor(() => expect(dialog.getByRole('button', { name: 'Add' })).toBeEnabled())
  })

  it('asks for a required key, and can add the server off without it', async () => {
    mocked.mcpDiscoverDetail.mockResolvedValue(detail({ required_env: ['API_KEY'] }) as never)
    const dialog = await openAdd()
    const key = await dialog.findByLabelText('API_KEY')
    expect(key).toHaveAttribute('type', 'password')
    expect(dialog.getByRole('button', { name: 'Add' })).toBeDisabled()
    await userEvent.click(dialog.getByRole('switch', { name: 'Kiro Crew' }))
    expect(dialog.getByRole('button', { name: 'Add' })).toBeEnabled()
    await userEvent.click(dialog.getByRole('switch', { name: 'Kiro Crew' }))
    await userEvent.type(key, 'abc')
    await userEvent.click(dialog.getByRole('button', { name: 'Add' }))
    expect(mocked.mcpDiscoverInstall).toHaveBeenCalledWith('official', 'io.example/weather', expect.objectContaining({ enable: true, env: { API_KEY: 'abc' } }))
  })

  it('asks for the key too when only Kiro CLI and IDE gets the server', async () => {
    mocked.mcpDiscoverDetail.mockResolvedValue(detail({ required_env: ['API_KEY'] }) as never)
    const dialog = await openAdd()
    await dialog.findByLabelText('API_KEY')
    await userEvent.click(dialog.getByRole('switch', { name: 'Kiro Crew' }))
    await userEvent.click(dialog.getByRole('switch', { name: 'Kiro CLI and IDE' }))
    expect(dialog.getByRole('button', { name: 'Add' })).toBeDisabled()
  })

  /** Adds the server for Kiro CLI and IDE too, which takes a second request. */
  async function addForBoth() {
    const dialog = await openAdd()
    await userEvent.click(await dialog.findByRole('switch', { name: 'Kiro CLI and IDE' }))
    await userEvent.click(dialog.getByRole('button', { name: 'Add' }))
    return dialog
  }

  it.each([
    ['fails', () => mocked.mcpApply.mockRejectedValueOnce(new Error('config is busy'))],
    ['is refused', () => mocked.mcpApply.mockResolvedValueOnce({ ok: false, error: 'config is busy' } as never)],
  ])('says the server was added when saving its switches %s, and closes onto its row', async (_, arrange) => {
    arrange()
    const dialog = await addForBoth()
    const notice = await dialog.findByTestId('mcp-add-switches-error')
    expect(notice).toHaveTextContent('weather')
    expect(notice).toHaveTextContent('config is busy')
    expect(dialog.queryByRole('button', { name: 'Add' })).toBeNull()
    // Nothing here saves any more, so nothing here can be changed.
    for (const name of ['Kiro Crew', 'Kiro CLI and IDE']) expect(dialog.getByRole('switch', { name })).toHaveAttribute('aria-disabled', 'true')
    expect(onAdded).not.toHaveBeenCalled()
    await userEvent.click(within(dialog.getByTestId('mcp-add-server').closest<HTMLElement>('[role=dialog]')!).getAllByRole('button', { name: 'Close' }).at(-1)!)
    expect(onAdded).toHaveBeenCalledWith('weather', 'in_part')
    expect(mocked.mcpDiscoverInstall).toHaveBeenCalledTimes(1)
  })

  it('says so when the switches were saved but the agent config was not', async () => {
    mocked.mcpApply.mockResolvedValueOnce({ ok: true, applied: 1, rebuild: { ok: false } } as never)
    const dialog = await addForBoth()
    expect(await dialog.findByText(/could not update the agent config/)).toBeVisible()
    expect(onAdded).not.toHaveBeenCalled()
    await userEvent.click(dialog.getAllByRole('button', { name: 'Close' }).at(-1)!)
    expect(onAdded).toHaveBeenCalledWith('weather', 'not_applied')
  })

  // The hand-off leaves the page, and the choice with it.
  it('offers no chat about a failed read once a switch was moved', async () => {
    const dialog = await openAdd()
    await dialog.findByTestId('mcp-add-plan')
    mocked.mcpDiscoverDetail.mockRejectedValue(new Error('gone'))
    await refetchDetail()
    expect(within(await dialog.findByTestId('mcp-add-load-error')).getByRole('button', { name: /Ask/ })).toBeVisible()
    await userEvent.click(dialog.getByRole('switch', { name: 'Kiro CLI and IDE' }))
    expect(within(dialog.getByTestId('mcp-add-load-error')).queryByRole('button', { name: /Ask/ })).toBeNull()
  })

  it('also turns it on for Kiro CLI and IDE when asked', async () => {
    const dialog = await openAdd()
    await userEvent.click(await dialog.findByRole('switch', { name: 'Kiro CLI and IDE' }))
    await userEvent.click(dialog.getByRole('button', { name: 'Add' }))
    await waitFor(() => expect(mocked.mcpApply).toHaveBeenCalledWith([{ name: 'weather', kirocrew: true, kiroGlobal: true }]))
  })

  it('switches a server off when its package manager added it on anyway', async () => {
    mocked.mcpDiscoverInstall.mockResolvedValue({ ok: true, name: 'weather', enabled: true } as never)
    const dialog = await openAdd()
    await dialog.findByTestId('mcp-add-plan')
    await userEvent.click(dialog.getByRole('switch', { name: 'Kiro Crew' }))
    await userEvent.click(dialog.getByRole('button', { name: 'Add' }))
    expect(mocked.mcpDiscoverInstall).toHaveBeenCalledWith('official', 'io.example/weather', expect.objectContaining({ enable: false }))
    await waitFor(() => expect(mocked.mcpApply).toHaveBeenCalledWith([{ name: 'weather', kirocrew: false, kiroGlobal: false }]))
    await waitFor(() => expect(onAdded).toHaveBeenCalledWith('weather', 'off'))
  })

  it('takes no edit while the server is being added', async () => {
    let answer = (_: unknown) => {}
    mocked.mcpDiscoverDetail.mockResolvedValue(detail({ required_env: ['API_KEY'] }) as never)
    mocked.mcpDiscoverInstall.mockReturnValueOnce(new Promise(resolve => { answer = resolve }) as never)
    const dialog = await openAdd()
    await userEvent.type(await dialog.findByLabelText('API_KEY'), 'abc')
    await userEvent.click(dialog.getByRole('button', { name: 'Add' }))
    expect(dialog.getByLabelText('API_KEY')).toBeDisabled()
    for (const name of ['Kiro Crew', 'Kiro CLI and IDE']) expect(dialog.getByRole('switch', { name })).toHaveAttribute('aria-disabled', 'true')
    answer({ ok: true, name: 'weather' })
    await waitFor(() => expect(onAdded).toHaveBeenCalledWith('weather', 'done'))
  })

  it('reads the entry again when it changed, instead of adding what was not shown', async () => {
    mocked.mcpDiscoverInstall.mockRejectedValueOnce(new ApiError(409, 'changed', '{"error":"changed","code":"plan_changed"}'))
    const dialog = await openAdd()
    await dialog.findByTestId('mcp-add-plan')
    mocked.mcpDiscoverDetail.mockResolvedValue(detail({ install_plan: { spec: { command: 'npx', args: ['-y', 'weather-mcp@2'] } } }) as never)
    await userEvent.click(dialog.getByRole('button', { name: 'Add' }))
    expect(await dialog.findByTestId('mcp-add-error')).toHaveTextContent('This entry changed since you opened it.')
    await waitFor(() => expect(dialog.getByTestId('mcp-add-plan')).toHaveTextContent('weather-mcp@2'))
    await userEvent.click(dialog.getByRole('button', { name: 'Add' }))
    expect(mocked.mcpDiscoverInstall).toHaveBeenLastCalledWith('official', 'io.example/weather', { enable: true, expected: { command: 'npx', args: ['-y', 'weather-mcp@2'] } })
  })

  it.each([
    ['a name that is taken', new ApiError(409, 'x', '{"error":"x"}'), 'mcp-add-error', 'You already have a server named weather. Remove it first to add this one.'],
    ['the name the gateway says is taken', new ApiError(409, 'x', '{"error":"name already in use","conflicts":["Weather"]}'), 'mcp-add-error', 'You already have a server named Weather. Remove it first to add this one.'],
    ['a taken name with its own code', new ApiError(409, 'x', '{"error":"x","code":"mcp_server_name_in_use"}'), 'mcp-add-error', 'You already have a server named weather. Remove it first to add this one.'],
    ["that the name is Kiro Crew's own", new ApiError(409, 'weather is built in', '{"error":"weather is built in","code":"mcp_server_builtin"}'), 'mcp-add-error', 'weather is built in'],
    ['a policy refusal', new ApiError(403, 'x', '{"error":"x","code":"blocked_by_policy"}'), 'mcp-policy-blocked', 'Your organization does not allow this server.'],
    ['any other failure', new Error('disk is full'), 'mcp-add-error', 'disk is full'],
  ])('says %s and keeps the dialog open', async (_, failure, testId, words) => {
    mocked.mcpDiscoverInstall.mockRejectedValueOnce(failure)
    const dialog = await openAdd()
    await dialog.findByTestId('mcp-add-plan')
    await userEvent.click(dialog.getByRole('button', { name: 'Add' }))
    expect(await dialog.findByTestId(testId)).toHaveTextContent(words)
    expect(onAdded).not.toHaveBeenCalled()
  })

  it('says when an entry has nothing to run', async () => {
    mocked.mcpDiscoverDetail.mockResolvedValue(detail({ install_plan: null }) as never)
    const dialog = await openAdd()
    expect(await dialog.findByTestId('mcp-add-no-plan')).toBeVisible()
    expect(dialog.getByRole('button', { name: 'Add' })).toBeDisabled()
  })

  it.each([['https://github.com/example/weather', 1], ['javascript:alert(1)', 0]])('links the source code only when it is a web address: %s', async (repo_url, links) => {
    mocked.mcpDiscover.mockResolvedValue(found([entry('weather', { repo_url })]) as never)
    const dialog = await openAdd()
    await dialog.findByTestId('mcp-add-plan')
    expect(dialog.queryAllByRole('link', { name: /Source code/ })).toHaveLength(links)
  })
})
