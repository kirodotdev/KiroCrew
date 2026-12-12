/**
 * The Settings ▸ Chat ▸ Sessions editor for `dashboard.session_favorites`.
 *
 * Load-bearing assertions:
 *   (1) a new favorite is drafted in the form and saved WHOLE, appended to the
 *       list;
 *   (2) a favorite that would start a plain New chat cannot be saved;
 *   (3) reorder and remove save the whole list in its new order;
 *   (4) "Save as favorite" (`?favorite_from=<key>`) opens the form prefilled
 *       from that session's store row and consumes the param; "Add a
 *       favorite…" (`?add=1`) opens an empty form once;
 *   (5) a refused save keeps the draft and says why.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { onTestFinished } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { useAgents } from '../hooks/useAgents'
import { createTestStore } from './helpers'
import type { RootState } from '../store'
import { sseSlots } from '../store/dashboardSlice'
import type { SessionFavorite } from '../lib/sessionFavorites'

const roster = vi.hoisted(() => ({ error: false, reload: vi.fn() }))
vi.mock('../hooks/useAgents', () => ({
  useAgents: vi.fn(() => ({
    reload: roster.reload,
    reloading: false,
    choices: [
      { name: 'kirocrew-bot', display_name: 'Kiro Bot', selection_kind: 'member', kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default', description: '', source: 'config' },
      { name: 'research-agent', selection_kind: 'template', kiro_agent: 'research-agent', workspace: 'default', memory_store: 'default', description: '', source: 'global' },
    ],
    get error() { return roster.error },
  })),
}))
const modelList = vi.hoisted(() => ({ failed: false, refetch: vi.fn() }))
vi.mock('../hooks/useAvailableModels', () => ({
  useAvailableModelsQuery: () => ({
    data: [{ name: 'auto', description: '' }, { name: 'm-large', description: '' }, { name: 'm-small', description: '' }],
    get isError() { return modelList.failed },
    isDegraded: false,
    isFetching: false,
    refetch: modelList.refetch,
  }),
}))

import { SessionFavoritesEditor } from '../pages/settings/ChatPanelSessionFavoritesEditor'

const BOT: SessionFavorite = { label: '', agent: 'kirocrew-bot', agent_kind: 'member', model: 'm-large', reasoning_effort: 'high', memory_mode: '' }
const TEMPORARY: SessionFavorite = { label: '', agent: '', agent_kind: '', model: 'm-small', reasoning_effort: '', memory_mode: 'temporary' }

let lastSearch = ''
function LocationProbe() {
  lastSearch = useLocation().search
  return null
}

const SESSION_ROW = { key: 'chat-7', messages: 3, running: false, agent: 'research-agent', agent_kind: 'template', model: 'm-large', reasoning_effort: 'xhigh', memory_mode: 'persistent' }

function renderEditor(favorites: SessionFavorite[], onSave = vi.fn().mockResolvedValue({}), entry = '/settings/chat/sessions', slotsLoaded = true) {
  const tree = (list: SessionFavorite[]) => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <MemoryRouter initialEntries={[entry]}>
          <SessionFavoritesEditor label="Favorite sessions" favorites={list} onSave={onSave} />
          <LocationProbe />
        </MemoryRouter>
      </Provider>
    </QueryClientProvider>
  )
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, approvalMode: 'normal', channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      slots: slotsLoaded ? [SESSION_ROW] : [],
      slotsLoaded,
    } as unknown as RootState['dashboard'],
  })
  renderEditor.store = store
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  qc.setQueryData(['dashboardConfig'], { session_favorites: favorites })
  const { rerender } = render(tree(favorites))
  // The list as another window left it, so a test can change it under an open form.
  renderEditor.relist = (list: SessionFavorite[]) => rerender(tree(list))
  return onSave
}
renderEditor.relist = (_list: SessionFavorite[]): void => {}
renderEditor.store = undefined as unknown as ReturnType<typeof createTestStore>

beforeEach(() => {
  lastSearch = ''
})
afterEach(() => vi.clearAllMocks())

/** Radix opens a menu by keyboard in jsdom (a pointer open needs PointerEvent). */
function openRowMenu(i: number) {
  fireEvent.keyDown(screen.getAllByLabelText(/^More actions for /)[i], { key: 'Enter' })
}

describe('SessionFavoritesEditor', () => {
  it('shows saved labels and summaries without reading the agent roster', () => {
    renderEditor([BOT, TEMPORARY, { ...BOT, label: 'Research' }])
    const summary = 'kirocrew-bot · m-large · High'
    const row = within(screen.getByTestId('session-favorite-0'))
    expect(row.getByText(summary)).toBeInTheDocument()
    expect(row.getByRole('button', { name: `More actions for ${summary}` })).toBeInTheDocument()
    expect(screen.getByTestId('session-favorite-1')).toHaveTextContent('m-small · Temporary')
    const namedRow = within(screen.getByTestId('session-favorite-2'))
    expect(namedRow.getByText('Research')).toBeInTheDocument()
    expect(namedRow.getByText(summary)).toBeInTheDocument()
    expect(useAgents).not.toHaveBeenCalled()
  })

  it('a new favorite cannot be saved until it sets something', () => {
    renderEditor([])
    fireEvent.click(screen.getByTestId('session-favorite-add'))
    expect(screen.getByTestId('session-favorite-save')).toBeDisabled()
    expect(screen.getByTestId('session-favorite-form')).toHaveTextContent('start the same chat as New')
  })

  it('the memory mode offers the Default Memory Mode, Incognito and Temporary, never Persistent', async () => {
    const onSave = renderEditor([])
    fireEvent.click(screen.getByTestId('session-favorite-add'))
    const mode = screen.getByRole('combobox', { name: 'Memory mode' })
    expect(mode).toHaveTextContent('Default Memory Mode')
    fireEvent.click(mode)
    await waitFor(() => expect(screen.getAllByRole('option').map(o => o.textContent)).toEqual(['Default Memory Mode', 'Incognito', 'Temporary']))
    fireEvent.click(screen.getByRole('option', { name: 'Temporary' }))
    fireEvent.click(await screen.findByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(onSave.mock.calls[0][0]).toEqual([{ label: '', agent: '', agent_kind: '', model: '', reasoning_effort: '', memory_mode: 'temporary' }])
  })

  it('a row carries Edit and one overflow button, which holds reorder and remove', async () => {
    renderEditor([BOT])
    const row = screen.getByTestId('session-favorite-0')
    expect(within(row).getAllByRole('button')).toHaveLength(2)
    openRowMenu(0)
    const items = (await screen.findAllByRole('menuitem')).map(el => el.textContent?.trim())
    expect(items).toEqual(expect.arrayContaining(['Move favorite up', 'Move favorite down', 'Remove favorite']))
  })

  it('reorder saves the whole list in its new order', async () => {
    const onSave = renderEditor([BOT, TEMPORARY])
    openRowMenu(1)
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Move favorite up' }))
    await waitFor(() => expect(onSave).toHaveBeenCalledWith([TEMPORARY, BOT]))
  })

  it('remove saves the list without that favorite', async () => {
    const onSave = renderEditor([BOT, TEMPORARY])
    openRowMenu(0)
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Remove favorite' }))
    await waitFor(() => expect(onSave).toHaveBeenCalledWith([TEMPORARY]))
  })

  it('the list holds still while a favorite is being edited', () => {
    renderEditor([BOT, TEMPORARY])
    fireEvent.click(screen.getAllByLabelText('Edit favorite')[0])
    for (const trigger of screen.getAllByLabelText(/^More actions for /)) expect(trigger).toBeDisabled()
  })

  it('an edit lands on its own row when another window reorders the list under the form', async () => {
    const onSave = renderEditor([BOT, TEMPORARY])
    fireEvent.click(screen.getAllByLabelText('Edit favorite')[0])
    renderEditor.relist([TEMPORARY, BOT])
    fireEvent.change(screen.getByPlaceholderText(/Kiro Bot/), { target: { value: 'Bot, high' } })
    fireEvent.click(screen.getByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledWith([TEMPORARY, { ...BOT, label: 'Bot, high' }]))
  })

  it('an edit whose row another window removed is saved as a new row, deleting nothing', async () => {
    const onSave = renderEditor([BOT, TEMPORARY])
    fireEvent.click(screen.getAllByLabelText('Edit favorite')[0])
    renderEditor.relist([TEMPORARY])
    fireEvent.change(screen.getByPlaceholderText(/Kiro Bot/), { target: { value: 'Bot, high' } })
    fireEvent.click(screen.getByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledWith([TEMPORARY, { ...BOT, label: 'Bot, high' }]))
  })

  it('a failed model list says so in the form and offers Retry', () => {
    modelList.failed = true
    onTestFinished(() => { modelList.failed = false })
    renderEditor([])
    fireEvent.click(screen.getByTestId('session-favorite-add'))
    expect(screen.getByTestId('session-favorite-models-error')).toHaveTextContent("Couldn't load the model list.")
    fireEvent.click(within(screen.getByTestId('session-favorite-form')).getByRole('button', { name: 'Retry' }))
    expect(modelList.refetch).toHaveBeenCalledTimes(1)
  })

  it('a failed agent list says so in the form and offers Retry', () => {
    roster.error = true
    onTestFinished(() => { roster.error = false })
    renderEditor([])
    fireEvent.click(screen.getByTestId('session-favorite-add'))
    expect(screen.getByTestId('session-favorite-form')).toHaveTextContent("Couldn't load the agent list.")
    fireEvent.click(within(screen.getByTestId('session-favorite-form')).getByRole('button', { name: 'Retry' }))
    expect(roster.reload).toHaveBeenCalledTimes(1)
  })

  it('Save as favorite opens the form prefilled from the session row and drops the param', async () => {
    const onSave = renderEditor([BOT], undefined, '/settings/chat/sessions?highlight=chat.favorite-sessions&favorite_from=chat-7')
    const form = await screen.findByTestId('session-favorite-form')
    expect(form).toHaveTextContent('research-agent')
    await waitFor(() => expect(lastSearch).toBe('?highlight=chat.favorite-sessions'))
    fireEvent.click(within(form).getByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    // The session's model rides as it is; a persistent session follows the default.
    expect(onSave.mock.calls[0][0]).toEqual([
      BOT,
      { label: '', agent: 'research-agent', agent_kind: 'template', model: 'm-large', reasoning_effort: 'xhigh', memory_mode: '' },
    ])
  })

  it('Save as favorite consumes the param without opening a form when the slot is missing', async () => {
    renderEditor([], undefined, '/settings/chat/sessions?highlight=chat.favorite-sessions&favorite_from=missing')
    await waitFor(() => expect(lastSearch).toBe('?highlight=chat.favorite-sessions'))
    expect(screen.queryByTestId('session-favorite-form')).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('Save as favorite opened before the slot list arrives waits for it', async () => {
    renderEditor([], undefined, '/settings/chat/sessions?favorite_from=chat-7', false)
    expect(screen.queryByTestId('session-favorite-form')).toBeNull()
    expect(lastSearch).toBe('?favorite_from=chat-7')
    act(() => { renderEditor.store.dispatch(sseSlots([SESSION_ROW] as unknown as Parameters<typeof sseSlots>[0])) })
    const form = await screen.findByTestId('session-favorite-form')
    expect(form).toHaveTextContent('research-agent')
    await waitFor(() => expect(lastSearch).toBe(''))
  })

  it('Add a favorite opens an empty form once and drops the param', async () => {
    renderEditor([BOT], undefined, '/settings/chat/favorite-sessions?highlight=chat.favorite-sessions&add=1')
    const form = await screen.findByTestId('session-favorite-form')
    expect(within(form).getByTestId('session-favorite-save')).toBeDisabled()
    await waitFor(() => expect(lastSearch).toBe('?highlight=chat.favorite-sessions'))
    fireEvent.click(within(form).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByTestId('session-favorite-form')).toBeNull()
    expect(screen.getByTestId('session-favorite-add')).toBeEnabled()
  })

  it('a refused save keeps the draft and says why', async () => {
    const onSave = vi.fn().mockRejectedValue(new Error('session_favorites must be a list; invalid: 0.model'))
    renderEditor([], onSave, '/settings/chat/sessions?favorite_from=chat-7')
    fireEvent.click(await screen.findByTestId('session-favorite-save'))
    expect(await screen.findByText(/invalid: 0\.model/)).toBeInTheDocument()
    expect(screen.getByTestId('session-favorite-form')).toBeInTheDocument()
  })
})
