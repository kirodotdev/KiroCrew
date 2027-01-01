import { beforeEach, describe, expect, it, vi } from 'vitest'
import { configureStore } from '@reduxjs/toolkit'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { WatchesSection } from './WatchesSection'
import { api } from '../../api/client'
import type { WatchEntry, WatchesView } from '../../api/client/watches'

vi.mock('../../api/client', () => ({
  api: {
    watches: vi.fn(),
    createWatch: vi.fn(),
    testWatch: vi.fn(),
    updateWatch: vi.fn(),
    setWebhooksEnabled: vi.fn(),
    deleteWatch: vi.fn(),
    watchTools: vi.fn(),
    members: vi.fn(() => Promise.resolve({ members: [] })),
    agentsInstalled: vi.fn(() => Promise.resolve([])),
  },
}))

const field = (name: string, over = {}) => ({ name, label: name, required: false, help: '', choices: [], ...over })

function view(watches: WatchEntry[] = [], over: Partial<WatchesView> = {}): WatchesView {
  return {
    watches,
    sources: [
      { kind: 'file', label: 'File', min_interval_seconds: 15, fields: [field('path', { required: true })] },
      {
        kind: 'github',
        label: 'GitHub',
        min_interval_seconds: 60,
        fields: [
          field('repo', { required: true }),
          field('events', { choices: ['pull_requests', 'comments', 'failed_checks'] }),
          field('self'),
        ],
      },
      {
        kind: 'mcp_tool',
        label: 'MCP server',
        min_interval_seconds: 300,
        fields: [field('server', { required: true }), field('tool', { required: true }), field('id', { required: true })],
      },
    ],
    presets: [{ id: 'jira', label: 'Jira issues', server_project: 'x/jira', params: { tool: 'jira_search', id: 'key' } }],
    servers: ['my-jira'],
    switch_enabled: true,
    max_watches: 50,
    default_interval_seconds: 300,
    max_interval_seconds: 86400,
    ...over,
  }
}

function watch(over: Partial<WatchEntry> = {}, state: Partial<WatchEntry['state']> = {}): WatchEntry {
  return {
    id: 'wat_1',
    label: 'Release notes',
    source: 'file',
    params: { path: '/n.txt' },
    target: { kind: 'chat', id: 'chat-1', label: 'Release' },
    instruction: 'Summarize it',
    interval_seconds: 300,
    enabled: true,
    paused_reason: '',
    created_at: 1,
    state: {
      baseline: true, partial: false, failures: 0, error_code: '', error: '', last_checked_at: null, last_woke_at: null, ...state,
    },
    ...over,
  }
}

const slot = { key: 'chat-1', title: 'Release', surface: '', agent: '', running: false }

function mount(data: WatchesView) {
  vi.mocked(api.watches).mockResolvedValue(data)
  const store = configureStore({ reducer: { dashboard: () => ({ slots: [slot] }) } })
  return render(
    <Provider store={store}>
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter><WatchesSection /></MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

const pick = async (name: string, option: string) => {
  fireEvent.click(screen.getByRole('button', { name }))
  fireEvent.click(await screen.findByRole('option', { name: new RegExp(option) }))
}

beforeEach(() => { vi.resetAllMocks() })

describe('WatchesSection', () => {
  it('shows a watch, whom it wakes and how it is doing', async () => {
    mount(view([watch({}, { baseline: false })]))
    const row = await screen.findByTestId('watch-wat_1')
    expect(row).toHaveTextContent('Release notes')
    expect(row).toHaveTextContent('Wakes Release')
    expect(row).toHaveTextContent(/Every 5\sminutes/)
    expect(row).toHaveTextContent('Not checked yet')
    expect(within(row).queryByTestId('watch-trouble')).toBeNull()
  })

  it('does not call a watch unchecked when only the time is not known', async () => {
    mount(view([watch()]))
    expect(await screen.findByTestId('watch-wat_1')).not.toHaveTextContent('Not checked yet')
  })

  it('says what is wrong in the reader\'s language above the gateway\'s words', async () => {
    mount(view([watch({}, { failures: 1, error_code: 'not_found', error: 'no such repository' })]))
    const trouble = within(await screen.findByTestId('watch-wat_1')).getByTestId('watch-trouble')
    expect(trouble).toHaveTextContent('What it checks was not found')
    expect(trouble).toHaveTextContent('no such repository')
  })

  it('says that a watch was paused by hand', async () => {
    mount(view([watch({ enabled: false, paused_reason: 'owner' })]))
    const row = await screen.findByTestId('watch-wat_1')
    expect(within(row).getByText('Paused by hand')).toBeInTheDocument()
    expect(within(row).queryByTestId('watch-trouble')).toBeNull()
  })

  it('says when the first check could not record everything', async () => {
    mount(view([watch({}, { partial: true })]))
    expect(await screen.findByText(/Some older open requests are not tracked/)).toBeInTheDocument()
  })

  it('says why a watch paused itself, and resumes it', async () => {
    mount(view([watch({ enabled: false, paused_reason: 'auth' }, { error_code: 'auth', error: 'gh auth login' })]))
    const row = await screen.findByTestId('watch-wat_1')
    expect(within(row).getByTestId('watch-trouble')).toHaveTextContent('It needs your sign-in or permission')
    expect(row).toHaveTextContent('gh auth login')
    expect(within(row).getByText('Paused after failures')).toBeInTheDocument()
    expect(within(row).getByRole('button', { name: /ask the agent/i })).toBeInTheDocument()
    vi.mocked(api.updateWatch).mockResolvedValue({ ok: true, watch: watch() })
    fireEvent.click(within(row).getByRole('switch', { name: 'Release notes' }))
    await waitFor(() => expect(api.updateWatch).toHaveBeenCalledWith('wat_1', { enabled: true }))
  })

  it('tests a watch and shows what is there without waking anyone', async () => {
    vi.mocked(api.testWatch).mockResolvedValue({
      ok: true, count: 3, new: 1, baseline: true, partial: true, items: [{ id: 'a', title: 'File changed: /n.txt', status: '', url: '' }],
    })
    mount(view([watch()]))
    fireEvent.click(within(await screen.findByTestId('watch-wat_1')).getByRole('button', { name: 'Test' }))
    const found = await screen.findByTestId('watch-test-result')
    expect(found).toHaveTextContent('Already there: 2')
    expect(found).toHaveTextContent('New: 1')
    expect(found).toHaveTextContent('Some older open requests are not tracked')
    expect(found).toHaveTextContent('File changed: /n.txt')
    expect(api.testWatch).toHaveBeenCalledWith({ id: 'wat_1' })
  })

  it('hands a failed test of a saved watch to the agent', async () => {
    vi.mocked(api.testWatch).mockResolvedValue({ ok: false, code: 'auth', error: 'sign in first' })
    mount(view([watch()]))
    const row = await screen.findByTestId('watch-wat_1')
    fireEvent.click(within(row).getByRole('button', { name: 'Test' }))
    expect(await within(row).findByText(/sign in first/)).toBeInTheDocument()
    expect(within(row).getByText(/It needs your sign-in or permission/)).toBeInTheDocument()
    expect(within(row).getByRole('button', { name: /ask the agent/i })).toBeInTheDocument()
  })

  it('does not call a failed test the last check', async () => {
    vi.mocked(api.testWatch).mockResolvedValue({ ok: false, code: 'unavailable', error: 'the command ended with code 2' })
    mount(view([watch()]))
    const row = await screen.findByTestId('watch-wat_1')
    fireEvent.click(within(row).getByRole('button', { name: 'Test' }))
    expect(await within(row).findByText(/The test failed/)).toBeInTheDocument()
    expect(within(row).queryByText(/The last check failed/)).toBeNull()
  })

  it('deletes only after a yes', async () => {
    vi.mocked(api.deleteWatch).mockResolvedValue({ ok: true })
    mount(view([watch()]))
    fireEvent.click(within(await screen.findByTestId('watch-wat_1')).getByRole('button', { name: 'Delete' }))
    const dialog = await screen.findByRole('dialog')
    expect(api.deleteWatch).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(api.deleteWatch).toHaveBeenCalledWith('wat_1'))
  })

  it('says when the webhook switch keeps watches from running', async () => {
    mount(view([watch()], { switch_enabled: false }))
    expect(await screen.findByText('Webhooks are off. Watches are not running.')).toBeInTheDocument()
    expect(within(screen.getByTestId('watch-wat_1')).getByText('Not running')).toBeInTheDocument()
    vi.mocked(api.setWebhooksEnabled).mockResolvedValue(undefined as never)
    vi.mocked(api.watches).mockResolvedValue(view([watch()]))
    fireEvent.click(screen.getByRole('button', { name: 'Turn on' }))
    await waitFor(() => expect(screen.queryByText('Not running')).toBeNull())
    expect(api.setWebhooksEnabled).toHaveBeenCalledWith(true)
  })

  it('creates a file watch for a chat', async () => {
    vi.mocked(api.createWatch).mockResolvedValue({ ok: true, watch: watch() })
    mount(view())
    fireEvent.click(await screen.findByRole('button', { name: 'New watch' }))
    const create = screen.getByRole('button', { name: 'Create' })
    const needed = screen.getByTestId('still-needed')
    expect(create).toBeDisabled()
    expect(needed).toHaveTextContent('Still needed: File')
    fireEvent.change(screen.getByRole('textbox', { name: 'File' }), { target: { value: '/n.txt' } })
    expect(needed).toHaveTextContent('Pick a chat')
    await pick('Pick a chat', 'Release')
    expect(needed).toBeEmptyDOMElement()
    fireEvent.click(create)
    await waitFor(() => expect(api.createWatch).toHaveBeenCalledWith({
      label: '',
      source: 'file',
      params: { path: '/n.txt' },
      target: { kind: 'chat', id: 'chat-1' },
      instruction: '',
      interval_seconds: 300,
    }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('shows every event checked at first and stores what is left', async () => {
    vi.mocked(api.testWatch).mockResolvedValue({ ok: false, code: 'auth', error: 'sign in with gh auth login' })
    mount(view())
    fireEvent.click(await screen.findByRole('button', { name: 'New watch' }))
    fireEvent.click(screen.getByRole('radio', { name: 'GitHub' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Repository' }), { target: { value: 'o/r' } })
    fireEvent.click(screen.getByRole('checkbox', { name: 'Comments' }))
    fireEvent.click(screen.getByRole('button', { name: 'Test' }))
    await waitFor(() => expect(api.testWatch).toHaveBeenCalledWith({
      source: 'github', params: { repo: 'o/r', events: 'pull_requests,failed_checks' },
    }))
    expect(await screen.findByText(/sign in with gh auth login/)).toBeInTheDocument()
    // It would leave the dialog and lose what was typed.
    expect(screen.queryByRole('button', { name: /ask the agent/i })).toBeNull()
  })

  it('brings the result of a test into view, each time it is run', async () => {
    const scrolled = vi.fn()
    const before = Element.prototype.scrollIntoView
    Element.prototype.scrollIntoView = scrolled
    try {
      vi.mocked(api.testWatch).mockResolvedValue({ ok: false, code: 'auth', error: 'sign in with gh auth login' })
      mount(view())
      fireEvent.click(await screen.findByRole('button', { name: 'New watch' }))
      fireEvent.click(screen.getByRole('radio', { name: 'GitHub' }))
      fireEvent.change(screen.getByRole('textbox', { name: 'Repository' }), { target: { value: 'o/r' } })
      scrolled.mockClear()
      const press = () => fireEvent.click(screen.getByRole('button', { name: 'Test' }))
      press()
      await waitFor(() => expect(scrolled).toHaveBeenCalledTimes(1))
      expect(scrolled.mock.contexts[0]).toHaveTextContent('sign in with gh auth login')
      press()
      await waitFor(() => expect(scrolled).toHaveBeenCalledTimes(2))
    } finally {
      Element.prototype.scrollIntoView = before
    }
  })

  it('fills in a ready-made service and keeps the server', async () => {
    vi.mocked(api.watchTools).mockResolvedValue({ ok: true, tools: [{ name: 'jira_search', description: '' }] })
    mount(view())
    fireEvent.click(await screen.findByRole('button', { name: 'New watch' }))
    fireEvent.click(screen.getByRole('radio', { name: 'MCP server' }))
    expect(screen.getByTestId('still-needed')).toHaveTextContent('Still needed: Server')
    await pick('Server', 'my-jira')
    expect(screen.getByTestId('still-needed')).toHaveTextContent('Still needed: Service')
    expect(screen.queryByRole('textbox', { name: 'Path to the ID' })).toBeNull()
    await pick('Service', 'Jira issues')
    await waitFor(() => expect(api.watchTools).toHaveBeenCalledWith('my-jira'))
    expect(screen.queryByRole('textbox', { name: 'Path to the ID' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'More options' }))
    expect(screen.getByRole('textbox', { name: 'Path to the ID' })).toHaveValue('key')
    vi.mocked(api.testWatch).mockResolvedValue({ ok: true, count: 3, new: 0, baseline: false, partial: false, items: [] })
    fireEvent.click(screen.getByRole('button', { name: 'Test' }))
    await waitFor(() => expect(api.testWatch).toHaveBeenCalledWith({
      source: 'mcp_tool', params: { server: 'my-jira', tool: 'jira_search', id: 'key' },
    }))
    expect(await screen.findByText('Already there: 3')).toBeInTheDocument()
  })

  it('asks for the paths of a server no ready-made settings fit', async () => {
    mount(view())
    fireEvent.click(await screen.findByRole('button', { name: 'New watch' }))
    fireEvent.click(screen.getByRole('radio', { name: 'MCP server' }))
    await pick('Service', 'Custom')
    expect(screen.getByRole('textbox', { name: 'Path to the ID' })).toHaveValue('')
  })

  it('says so when the list cannot be read', async () => {
    vi.mocked(api.watches).mockRejectedValue(new Error('down'))
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter><WatchesSection /></MemoryRouter>
      </QueryClientProvider>,
    )
    expect(await screen.findByText(/Could not read your watches/)).toBeInTheDocument()
  })
})
