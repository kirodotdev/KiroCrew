/**
 * The Settings ▸ Chat ▸ Sessions editor for `dashboard.session_favorites`.
 *
 * Load-bearing assertions:
 *   (1) a new favorite is drafted in the form and saved WHOLE, appended to the
 *       list, with the active harness recorded beside its model;
 *   (2) a favorite that would start a plain New chat cannot be saved;
 *   (3) reorder and remove save the whole list in its new order;
 *   (4) "Save as favorite" (`?favorite_from=<key>`) opens the form prefilled
 *       from that session and consumes the param;
 *   (5) a refused save keeps the draft and says why.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { onTestFinished } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { createTestStore } from './helpers'
import type { RootState } from '../store'
import type { SessionFavorite } from '../lib/sessionFavorites'

const roster = vi.hoisted(() => ({ error: false, reload: vi.fn() }))
vi.mock('../hooks/useAgents', () => ({
  useAgents: () => ({
    reload: roster.reload,
    reloading: false,
    choices: [
      { name: 'kirocrew-bot', display_name: 'Kiro Bot', selection_kind: 'member', kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default', description: '', source: 'config' },
      { name: 'research-agent', selection_kind: 'template', kiro_agent: 'research-agent', workspace: 'default', memory_store: 'default', description: '', source: 'global' },
    ],
    get error() { return roster.error },
  }),
}))
vi.mock('../hooks/useAvailableModels', () => ({
  useAvailableModels: () => [{ name: 'auto', description: '' }, { name: 'm-large', description: '' }, { name: 'm-small', description: '' }],
}))
vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<string, unknown>, { get: () => vi.fn().mockResolvedValue({}) }),
}))

import { SessionFavoritesEditor } from '../pages/settings/ChatPanelSessionFavoritesEditor'

const BOT: SessionFavorite = { label: '', agent: 'kirocrew-bot', agent_kind: 'member', model: 'm-large', reasoning_effort: 'high', memory_mode: 'persistent', backend: 'kas' }
const TEMPORARY: SessionFavorite = { label: '', agent: '', agent_kind: '', model: 'm-small', reasoning_effort: '', memory_mode: 'temporary', backend: 'kas' }

let lastSearch = ''
function LocationProbe() {
  lastSearch = useLocation().search
  return null
}

function renderEditor(favorites: SessionFavorite[], onSave = vi.fn().mockResolvedValue({}), entry = '/settings/chat/sessions') {
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, approvalMode: 'normal', channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      slots: [{ key: 'chat-7', messages: 3, running: false, agent: 'research-agent', agent_kind: 'template', model: 'm-large', reasoning_effort: 'xhigh', memory_mode: 'persistent' }],
    } as unknown as RootState['dashboard'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  qc.setQueryData(['dashboardConfig'], { session_favorites: favorites })
  qc.setQueryData(['kirocrewConfig'], { agent: { acp_backend: 'kas' } })
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <MemoryRouter initialEntries={[entry]}>
          <SessionFavoritesEditor label="Favorite sessions" favorites={favorites} onSave={onSave} />
          <LocationProbe />
        </MemoryRouter>
      </Provider>
    </QueryClientProvider>,
  )
  return onSave
}

beforeEach(() => { lastSearch = '' })
afterEach(() => vi.clearAllMocks())

/** Radix opens a menu by keyboard in jsdom (a pointer open needs PointerEvent). */
function openRowMenu(i: number) {
  fireEvent.keyDown(screen.getAllByLabelText(/^More actions for /)[i], { key: 'Enter' })
}

describe('SessionFavoritesEditor', () => {
  it('lists each favorite by its summary', () => {
    renderEditor([BOT, TEMPORARY])
    expect(screen.getByTestId('session-favorite-0')).toHaveTextContent('Kiro Bot · m-large · High')
    expect(screen.getByTestId('session-favorite-1')).toHaveTextContent('m-small · Temporary')
  })

  it('a new favorite cannot be saved until it sets something', () => {
    renderEditor([])
    fireEvent.click(screen.getByTestId('session-favorite-add'))
    expect(screen.getByTestId('session-favorite-save')).toBeDisabled()
    expect(screen.getByTestId('session-favorite-form')).toHaveTextContent('start the same chat as New')
  })

  it('a row carries Edit and one overflow button, which holds reorder and remove', async () => {
    renderEditor([BOT])
    const row = screen.getByTestId('session-favorite-0')
    expect(within(row).getAllByRole('button')).toHaveLength(2)
    openRowMenu(0)
    const items = (await screen.findAllByRole('menuitem')).map(el => el.textContent?.trim())
    expect(items).toEqual(['Move favorite up', 'Move favorite down', 'Remove favorite'])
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

  it('an edit that keeps the model keeps the backend it was saved for', async () => {
    const onClaude = { ...BOT, backend: 'claude' }
    const onSave = renderEditor([onClaude])
    fireEvent.click(screen.getByLabelText('Edit favorite'))
    fireEvent.change(screen.getByPlaceholderText(/Kiro Bot/), { target: { value: 'Bot, high' } })
    fireEvent.click(screen.getByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledWith([{ ...onClaude, label: 'Bot, high' }]))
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

  it('Save as favorite opens the form prefilled from that session and consumes the param', async () => {
    const onSave = renderEditor([BOT], undefined, '/settings/chat/sessions?highlight=chat.favorite-sessions&favorite_from=chat-7')
    const form = await screen.findByTestId('session-favorite-form')
    expect(form).toHaveTextContent('research-agent')
    await waitFor(() => expect(lastSearch).not.toContain('favorite_from'))
    expect(lastSearch).toContain('highlight=chat.favorite-sessions')
    fireEvent.click(screen.getByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(onSave.mock.calls[0][0]).toEqual([
      BOT,
      { label: '', agent: 'research-agent', agent_kind: 'template', model: 'm-large', reasoning_effort: 'xhigh', memory_mode: 'persistent', backend: 'kas' },
    ])
  })

  it('a refused save keeps the draft and says why', async () => {
    const onSave = vi.fn().mockRejectedValue(new Error('session_favorites must be a list; invalid: 0.model'))
    renderEditor([], onSave, '/settings/chat/sessions?favorite_from=chat-7')
    fireEvent.click(await screen.findByTestId('session-favorite-save'))
    expect(await screen.findByText(/invalid: 0\.model/)).toBeInTheDocument()
    expect(screen.getByTestId('session-favorite-form')).toBeInTheDocument()
  })
})
