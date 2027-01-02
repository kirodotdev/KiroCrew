/**
 * The Settings ▸ Chat ▸ Sessions editor for `dashboard.session_favorites`.
 *
 * Load-bearing assertions:
 *   (1) a new favorite is drafted in the form and saved WHOLE, appended to the
 *       list;
 *   (2) a favorite that would start a plain New chat cannot be saved;
 *   (3) reorder and remove save the whole list in its new order, and every
 *       change is applied to the list as saved, so a favorite another tab
 *       saved since this one read the list survives it;
 *   (4) "Save as favorite" (`?favorite_from=<key>`) opens the form prefilled
 *       from that session's store row and consumes the param, and opens
 *       none on a full list;
 *   (5) a refused save keeps the draft and says why.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { onTestFinished } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation, useNavigate } from 'react-router-dom'
import { api } from '../api/client'
import { defaultAgentQuery } from '../api/defaultAgentQuery'
import { useAgents } from '../hooks/useAgents'
import { createTestStore } from './helpers'
import type { RootState } from '../store'
import { sseSlots } from '../store/dashboardSlice'
import { EMPTY_FAVORITE, SESSION_FAVORITES_MAX, type SessionFavorite } from '../lib/sessionFavorites'

// `sourceFor` answers the catalog's `session_source`: as the server does, the
// session's agent, kind and project in the store unless a test makes the two
// disagree. Each hook instance answers for the first key it was asked about, as
// the real hook still holds its last answer when its key changes, until a new read lands.
type Source = { agent: string; agent_kind: '' | 'member' | 'template'; project: string }
const roster = vi.hoisted(() => ({ error: false, reload: vi.fn(), sourceFor: (_key?: string): Source | null => null }))
vi.mock('../hooks/useAgents', async () => {
  const { useRef } = await import('react')
  return { useAgents: vi.fn((_trigger: number, key?: string) => ({
    sessionSource: roster.sourceFor(useRef(key).current),
    reload: roster.reload,
    reloading: false,
    choices: [
      { name: 'kirocrew-bot', display_name: 'Kiro Bot', selection_kind: 'member', kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default', description: '', source: 'config' },
      { name: 'research-agent', selection_kind: 'template', kiro_agent: 'research-agent', workspace: 'default', memory_store: 'default', description: '', source: 'global' },
    ],
    // The source session's roster, folded to one row per name: a Bot hides a
    // template of its name, as the fold does.
    agents: [
      { name: 'kirocrew-bot', selection_kind: 'member', kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default', description: '', source: 'config' },
      { name: 'kirocrew-agent', selection_kind: 'template', kiro_agent: 'kirocrew-agent', workspace: 'default', memory_store: 'default', description: '', source: 'global' },
      { name: 'reviewer', selection_kind: 'template', kiro_agent: 'reviewer', workspace: 'default', memory_store: 'default', description: '', source: 'global' },
      { name: 'reviewer-bot', selection_kind: 'member', kiro_agent: 'reviewer-bot', workspace: 'default', memory_store: 'reviewer-bot', description: '', source: 'config' },
    ],
    // That session's template rows before the fold, with the scope each resolves
    // from: `research-agent` and the template `kirocrew-bot` only its project
    // declares, `shadowed` its project declares over a global one of the name,
    // and `reviewer-bot` a global template a Bot of its name hides in `agents`.
    templateScopes: new Map([
      ['kirocrew-agent', 'global'], ['reviewer', 'global'], ['reviewer-bot', 'global'],
      ['research-agent', 'project'], ['kirocrew-bot', 'project'], ['shadowed', 'project'],
    ]),
    get error() { return roster.error },
  })) }
})
const modelList = vi.hoisted(() => ({ failed: false, refetch: vi.fn() }))
vi.mock('../hooks/useAvailableModels', () => ({
  useAvailableModelsQuery: () => ({
    data: [{ name: 'auto', description: '' }, { name: 'm-large', description: '' }, { name: 'm-small', description: '' }, { name: 'm-plain', description: '' }],
    get isError() { return modelList.failed },
    isDegraded: false,
    isFetching: false,
    refetch: modelList.refetch,
  }),
}))
// The fixture models (`m-*`) stand for models that take an effort, except
// `m-plain`, which stands for a named model that takes none; every other name,
// `auto` included, goes through the real capability rule.
vi.mock('../lib/effort', async (orig) => {
  const real = await orig<typeof import('../lib/effort')>()
  return {
    ...real,
    modelSupportsEffort: (m: string | undefined) => m !== 'm-plain' && (!!m?.startsWith('m-') || real.modelSupportsEffort(m)),
  }
})

import { SessionFavoritesEditor } from '../pages/settings/ChatPanelSessionFavoritesEditor'

const BOT: SessionFavorite = { label: '', agent: 'kirocrew-bot', agent_kind: 'member', model: 'm-large', reasoning_effort: 'high', memory_mode: '', project: '' }
const TEMPORARY: SessionFavorite = { label: '', agent: '', agent_kind: '', model: 'm-small', reasoning_effort: '', memory_mode: 'temporary', project: '' }
const DEFAULT_AGENT = { default_agent: 'kirocrew', default_template: 'KiroPkg-kirocrew-agent', default_template_stamp: 'kirocrew-agent', overridden: false }

let lastSearch = ''
let navigateTo: (to: string) => void = () => {}
function LocationProbe() {
  lastSearch = useLocation().search
  navigateTo = useNavigate()
  return null
}

const SESSION_ROW = { key: 'chat-7', messages: 3, running: false, agent: 'research-agent', agent_kind: 'template', model: 'm-large', reasoning_effort: 'xhigh', memory_mode: 'persistent', project: '/work/research' }

/** The list as saved on the server. `onSave` applies the editor's change to it,
 *  as the page does, and records each list written. */
const server = { saved: [] as SessionFavorite[], writes: [] as SessionFavorite[][] }
const writeToServer = () => vi.fn(async (change: (saved: SessionFavorite[]) => SessionFavorite[]) => {
  server.saved = change([...server.saved])
  server.writes.push(server.saved)
  return {}
})

function renderEditor(
  favorites: SessionFavorite[], onSave: ReturnType<typeof vi.fn> = writeToServer(),
  entry = '/settings/chat/sessions', slotsLoaded = true, listLoading = false,
  qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } }),
) {
  server.saved = [...favorites]
  server.writes = []
  const tree = (list: SessionFavorite[], loaded = true) => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <MemoryRouter initialEntries={[entry]}>
          <SessionFavoritesEditor label="Favorite sessions" favorites={list} onSave={onSave} loaded={loaded} />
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
  roster.sourceFor = key => {
    const row = (store.getState().dashboard.slots as Array<{ key: string; agent?: string; agent_kind?: Source['agent_kind']; project?: string }>).find(s => s.key === key)
    return row ? { agent: row.agent ?? '', agent_kind: row.agent_kind ?? '', project: row.project ?? '' } : null
  }
  qc.setQueryData(['dashboardConfig'], { session_favorites: favorites })
  // Still loading, ChatPanel hands the editor an empty list, disabled.
  const { rerender } = render(listLoading ? tree([], false) : tree(favorites))
  // The list as another window saved it, shown here too, so a test can change
  // it under an open form.
  renderEditor.relist = (list: SessionFavorite[], loaded = true) => { server.saved = [...list]; rerender(tree(list, loaded)) }
  return onSave
}
renderEditor.relist = (_list: SessionFavorite[], _loaded = true): void => {}
renderEditor.store = undefined as unknown as ReturnType<typeof createTestStore>

beforeEach(() => {
  lastSearch = ''
  // An agent-less slot is stamped with the declared name, not the file stem.
  vi.spyOn(api, 'defaultAgent')
  vi.mocked(api.defaultAgent).mockReset()
  vi.mocked(api.defaultAgent).mockResolvedValue(DEFAULT_AGENT)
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
    // Unlabelled: what it starts on the first line, how it runs on the second.
    expect(row.getByText('kirocrew-bot · m-large')).toBeInTheDocument()
    expect(row.getByText('High')).toBeInTheDocument()
    expect(row.getByRole('button', { name: `More actions for ${summary}` })).toBeInTheDocument()
    expect(within(screen.getByTestId('session-favorite-1')).getByText('m-small')).toBeInTheDocument()
    expect(within(screen.getByTestId('session-favorite-1')).getByText('Temporary')).toBeInTheDocument()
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
    expect(server.writes).toEqual([[{ label: '', agent: '', agent_kind: '', model: '', reasoning_effort: '', memory_mode: 'temporary', project: '' }]])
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
    renderEditor([BOT, TEMPORARY])
    openRowMenu(1)
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Move favorite up' }))
    await waitFor(() => expect(server.writes).toEqual([[TEMPORARY, BOT]]))
  })

  it('remove saves the list without that favorite', async () => {
    renderEditor([BOT, TEMPORARY])
    openRowMenu(0)
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Remove favorite' }))
    await waitFor(() => expect(server.writes).toEqual([[TEMPORARY]]))
  })

  // Another tab saved OTHER after this one read the list; this page still
  // shows the list without it. Each change keeps it.
  const OTHER: SessionFavorite = { ...TEMPORARY, label: 'From another tab' }

  it('an add keeps a favorite another tab saved since the list was shown', async () => {
    renderEditor([BOT])
    server.saved = [BOT, OTHER]
    fireEvent.click(screen.getByTestId('session-favorite-add'))
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'New one' } })
    fireEvent.click(screen.getByRole('combobox', { name: 'Memory mode' }))
    fireEvent.click(await screen.findByRole('option', { name: 'Incognito' }))
    fireEvent.click(screen.getByTestId('session-favorite-save'))
    await waitFor(() => expect(server.writes).toEqual([[BOT, OTHER, { ...EMPTY_FAVORITE, label: 'New one', memory_mode: 'incognito' }]]))
  })

  it('a saved effort on a model that takes none is shown, said, and must be cleared before saving', async () => {
    const ON_PLAIN: SessionFavorite = { ...BOT, model: 'm-plain', reasoning_effort: 'high' }
    renderEditor([ON_PLAIN])
    fireEvent.click(screen.getByLabelText('Edit favorite'))
    const form = screen.getByTestId('session-favorite-form')
    const effort = screen.getByRole('combobox', { name: 'Reasoning effort' })
    expect(effort).toHaveTextContent('High')
    expect(form).toHaveTextContent("Reasoning effort doesn't apply to this model.")
    expect(screen.getByTestId('session-favorite-save')).toBeDisabled()
    fireEvent.click(effort)
    await waitFor(() => expect(screen.getAllByRole('option')).toHaveLength(2))
    fireEvent.click(screen.getAllByRole('option')[0])
    fireEvent.click(await screen.findByTestId('session-favorite-save'))
    await waitFor(() => expect(server.writes).toEqual([[{ ...ON_PLAIN, reasoning_effort: '' }]]))
  })

  it('picking a named model that takes no effort clears the level and offers only the default', async () => {
    renderEditor([BOT])
    fireEvent.click(screen.getByLabelText('Edit favorite'))
    expect(screen.getByRole('combobox', { name: 'Reasoning effort' })).toHaveTextContent('High')
    fireEvent.click(screen.getByRole('button', { name: 'Model' }))
    fireEvent.click(await screen.findByRole('option', { name: 'm-plain' }))
    const effort = screen.getByRole('combobox', { name: 'Reasoning effort' })
    await waitFor(() => expect(effort).not.toHaveTextContent('High'))
    expect(effort).toBeDisabled()
    expect(screen.getByTestId('session-favorite-form')).toHaveTextContent("Reasoning effort doesn't apply to this model.")
    fireEvent.click(screen.getByTestId('session-favorite-save'))
    await waitFor(() => expect(server.writes).toEqual([[{ ...BOT, model: 'm-plain', reasoning_effort: '' }]]))
  })

  // On `auto` the model is picked when the chat starts, and whether it takes an
  // effort there depends on the harness, so the editor keeps the level.
  it('picking auto keeps the level and every effort choice', async () => {
    renderEditor([BOT])
    fireEvent.click(screen.getByLabelText('Edit favorite'))
    fireEvent.click(screen.getByRole('button', { name: 'Model' }))
    fireEvent.click(await screen.findByRole('option', { name: 'auto' }))
    const effort = screen.getByRole('combobox', { name: 'Reasoning effort' })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Model' })).toHaveTextContent('auto'))
    expect(effort).toHaveTextContent('High')
    expect(effort).toBeEnabled()
    expect(screen.getByTestId('session-favorite-form')).not.toHaveTextContent("Reasoning effort doesn't apply to this model.")
    fireEvent.click(screen.getByTestId('session-favorite-save'))
    await waitFor(() => expect(server.writes).toEqual([[{ ...BOT, model: 'auto' }]]))
  })

  it('an edit keeps a favorite another tab saved since the list was shown', async () => {
    renderEditor([BOT])
    server.saved = [BOT, OTHER]
    fireEvent.click(screen.getByLabelText('Edit favorite'))
    fireEvent.change(screen.getByPlaceholderText(/Kiro Bot/), { target: { value: 'Bot, high' } })
    fireEvent.click(screen.getByTestId('session-favorite-save'))
    await waitFor(() => expect(server.writes).toEqual([[{ ...BOT, label: 'Bot, high' }, OTHER]]))
  })

  it('a reorder keeps a favorite another tab saved since the list was shown', async () => {
    renderEditor([BOT, TEMPORARY])
    server.saved = [BOT, TEMPORARY, OTHER]
    openRowMenu(1)
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Move favorite up' }))
    await waitFor(() => expect(server.writes).toEqual([[TEMPORARY, BOT, OTHER]]))
  })

  it('a move goes past the neighbour this page shows, even with a row another tab put between them', async () => {
    renderEditor([BOT, TEMPORARY])
    server.saved = [BOT, OTHER, TEMPORARY]
    openRowMenu(1)
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Move favorite up' }))
    await waitFor(() => expect(server.writes).toEqual([[TEMPORARY, BOT, OTHER]]))
  })

  it('a move down goes past the shown neighbour wherever it is now', async () => {
    renderEditor([BOT, TEMPORARY])
    server.saved = [BOT, OTHER, TEMPORARY]
    openRowMenu(0)
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Move favorite down' }))
    await waitFor(() => expect(server.writes).toEqual([[OTHER, TEMPORARY, BOT]]))
  })

  it('a remove keeps a favorite another tab saved since the list was shown, and takes out the row it names', async () => {
    renderEditor([BOT, TEMPORARY])
    server.saved = [OTHER, BOT, TEMPORARY]
    openRowMenu(1)
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Remove favorite' }))
    await waitFor(() => expect(server.writes).toEqual([[OTHER, BOT]]))
  })

  it('an add that another tab already saved writes no second copy', async () => {
    const incognito = { ...EMPTY_FAVORITE, memory_mode: 'incognito' }
    renderEditor([BOT])
    server.saved = [BOT, incognito]
    fireEvent.click(screen.getByTestId('session-favorite-add'))
    fireEvent.click(screen.getByRole('combobox', { name: 'Memory mode' }))
    fireEvent.click(await screen.findByRole('option', { name: 'Incognito' }))
    fireEvent.click(screen.getByTestId('session-favorite-save'))
    await waitFor(() => expect(server.writes).toEqual([[BOT, incognito]]))
  })

  it('an edit that makes a row match another writes the list holding it once', async () => {
    const named = { ...BOT, label: 'Bot, high' }
    renderEditor([BOT, named])
    fireEvent.click(screen.getAllByLabelText('Edit favorite')[0])
    fireEvent.change(screen.getByPlaceholderText(/Kiro Bot/), { target: { value: 'Bot, high' } })
    fireEvent.click(screen.getByTestId('session-favorite-save'))
    await waitFor(() => expect(server.writes).toEqual([[named]]))
  })

  it('a remove whose row another tab already removed deletes nothing else', async () => {
    renderEditor([BOT, TEMPORARY])
    server.saved = [TEMPORARY, OTHER]
    openRowMenu(0)
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Remove favorite' }))
    await waitFor(() => expect(server.writes).toEqual([[TEMPORARY, OTHER]]))
  })

  it('the list holds still while a favorite is being edited', () => {
    renderEditor([BOT, TEMPORARY])
    fireEvent.click(screen.getAllByLabelText('Edit favorite')[0])
    for (const trigger of screen.getAllByLabelText(/^More actions for /)) expect(trigger).toBeDisabled()
  })

  it('an edit lands on its own row when another window reorders the list under the form', async () => {
    renderEditor([BOT, TEMPORARY])
    fireEvent.click(screen.getAllByLabelText('Edit favorite')[0])
    renderEditor.relist([TEMPORARY, BOT])
    fireEvent.change(screen.getByPlaceholderText(/Kiro Bot/), { target: { value: 'Bot, high' } })
    fireEvent.click(screen.getByTestId('session-favorite-save'))
    await waitFor(() => expect(server.writes).toEqual([[TEMPORARY, { ...BOT, label: 'Bot, high' }]]))
  })

  it('an edit whose row another window removed is saved as a new row, deleting nothing', async () => {
    renderEditor([BOT, TEMPORARY])
    fireEvent.click(screen.getAllByLabelText('Edit favorite')[0])
    renderEditor.relist([TEMPORARY])
    fireEvent.change(screen.getByPlaceholderText(/Kiro Bot/), { target: { value: 'Bot, high' } })
    fireEvent.click(screen.getByTestId('session-favorite-save'))
    await waitFor(() => expect(server.writes).toEqual([[TEMPORARY, { ...BOT, label: 'Bot, high' }]]))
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
    // The session's model rides as it is; a persistent session follows the default;
    // the agent template keeps the project the session runs in.
    expect(server.writes[0]).toEqual([
      BOT,
      { label: '', agent: 'research-agent', agent_kind: 'template', model: 'm-large', reasoning_effort: 'xhigh', memory_mode: '', project: '/work/research' },
    ])
  })

  it.each([
    { catalogFails: true, defaultFails: false },
    { catalogFails: false, defaultFails: true },
    { catalogFails: true, defaultFails: true },
  ])('keeps the prefill link and retries the failed reads (catalog=$catalogFails, default agent=$defaultFails)', async ({ catalogFails, defaultFails }) => {
    roster.error = catalogFails
    onTestFinished(() => { roster.error = false })
    if (defaultFails) {
      // The query surfaces a deadline immediately, without an automatic retry.
      vi.mocked(api.defaultAgent).mockRejectedValueOnce(new DOMException('deadline', 'TimeoutError'))
    }
    const search = '?highlight=chat.favorite-sessions&favorite_from=chat-7'
    const onSave = renderEditor([], undefined, `/settings/chat/sessions${search}`, false)
    const row = catalogFails ? SESSION_ROW : { ...SESSION_ROW, agent: 'kirocrew-agent' }
    act(() => { renderEditor.store.dispatch(sseSlots([row] as unknown as Parameters<typeof sseSlots>[0])) })

    await waitFor(() => {
      const notice = screen.getByRole('alert')
      if (catalogFails) expect(notice).toHaveTextContent("Couldn't load the agent list.")
      if (defaultFails) expect(notice).toHaveTextContent('Couldn’t read which custom agent new sessions use.')
    })
    expect(screen.queryByTestId('session-favorite-form')).toBeNull()
    expect(lastSearch).toBe(search)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(roster.reload).toHaveBeenCalledTimes(catalogFails ? 1 : 0)
    if (catalogFails) {
      // Deliver the recovered catalog on the hook's next render.
      roster.error = false
      renderEditor.relist([])
    }
    const form = await screen.findByTestId('session-favorite-form')
    await waitFor(() => expect(lastSearch).toBe('?highlight=chat.favorite-sessions'))
    expect(api.defaultAgent).toHaveBeenCalledTimes(defaultFails ? 2 : 1)
    expect(screen.queryByRole('alert')).toBeNull()
    fireEvent.click(within(form).getByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(server.writes[0][0]).toMatchObject(catalogFails
      ? { agent: 'research-agent', project: '/work/research' }
      : { agent: '', project: '' })
  })

  it('keeps the link through a failed refetch of a cached default agent', async () => {
    const qc = new QueryClient()
    qc.setQueryData(defaultAgentQuery.queryKey, { default_template_stamp: 'old-default' }, { updatedAt: 1 })
    let rejectRead!: (reason: Error) => void
    let finishRetry!: (answer: typeof DEFAULT_AGENT) => void
    vi.mocked(api.defaultAgent)
      .mockImplementationOnce(() => new Promise((_, reject) => { rejectRead = reject }))
      .mockImplementationOnce(() => new Promise(resolve => { finishRetry = resolve }))
    const search = '?highlight=chat.favorite-sessions&favorite_from=chat-7'
    const onSave = renderEditor([], undefined, `/settings/chat/sessions${search}`, false, false, qc)
    const row = { ...SESSION_ROW, agent: 'kirocrew-agent' }
    act(() => { renderEditor.store.dispatch(sseSlots([row] as unknown as Parameters<typeof sseSlots>[0])) })
    expect(api.defaultAgent).toHaveBeenCalledOnce()
    expect(screen.queryByTestId('session-favorite-form')).toBeNull()
    expect(lastSearch).toBe(search)
    rejectRead(new DOMException('deadline', 'TimeoutError'))
    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent('Couldn’t read which custom agent new sessions use.')
    expect(lastSearch).toBe(search)
    const retry = within(notice).getByRole('button', { name: 'Retry' })
    fireEvent.click(retry)
    await waitFor(() => expect(retry).toHaveAttribute('aria-busy', 'true'))
    expect(screen.getByRole('alert')).toBe(notice)
    expect(lastSearch).toBe(search)
    finishRetry(DEFAULT_AGENT)
    const form = await screen.findByTestId('session-favorite-form')
    await waitFor(() => expect(lastSearch).toBe('?highlight=chat.favorite-sessions'))
    fireEvent.click(within(form).getByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledOnce())
    expect(server.writes[0][0]).toMatchObject({ agent: '', project: '' })
    expect(api.defaultAgent).toHaveBeenCalledTimes(2)
  })

  it.each(['Add', 'Edit'])('drops a failed prefill link when a manual %s form opens', async action => {
    vi.mocked(api.defaultAgent).mockRejectedValueOnce(new DOMException('deadline', 'TimeoutError'))
    renderEditor([BOT], undefined, '/settings/chat/sessions?highlight=chat.favorite-sessions&favorite_from=chat-7')
    await screen.findByRole('alert')
    fireEvent.click(action === 'Add' ? screen.getByTestId('session-favorite-add') : screen.getByLabelText('Edit favorite'))
    const form = screen.getByTestId('session-favorite-form')
    await waitFor(() => expect(lastSearch).toBe('?highlight=chat.favorite-sessions'))
    fireEvent.click(within(form).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByTestId('session-favorite-form')).toBeNull()
    expect(api.defaultAgent).toHaveBeenCalledOnce()
  })

  it('an open manual form consumes a prefill link while the config read has failed', async () => {
    renderEditor([BOT])
    fireEvent.click(screen.getByLabelText('Edit favorite'))
    const form = screen.getByTestId('session-favorite-form')
    fireEvent.change(within(form).getByRole('textbox'), { target: { value: 'Manual draft' } })
    renderEditor.relist([BOT], false)
    act(() => { navigateTo('/settings/chat/favorite-sessions?highlight=chat.favorite-sessions&favorite_from=chat-7') })
    await waitFor(() => expect(lastSearch).toBe('?highlight=chat.favorite-sessions'))
    expect(within(form).getByRole('textbox')).toHaveValue('Manual draft')
    fireEvent.click(within(form).getByRole('button', { name: 'Cancel' }))
    renderEditor.relist([BOT])
    expect(screen.queryByTestId('session-favorite-form')).toBeNull()
    expect(api.defaultAgent).not.toHaveBeenCalled()
  })

  it('a template favorite names its project folder, and picking another agent drops the project', async () => {
    const LOCAL: SessionFavorite = { ...BOT, agent: 'research-agent', agent_kind: 'template', reasoning_effort: '', project: '/work/research' }
    renderEditor([LOCAL])
    expect(screen.getByTestId('session-favorite-0')).toHaveTextContent('research-agent · research · m-large')
    fireEvent.click(screen.getByLabelText('Edit favorite'))
    fireEvent.click(screen.getByRole('button', { name: 'Agent or Bot' }))
    fireEvent.click(await screen.findByRole('option', { name: /Kiro Bot/ }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Agent or Bot' })).toHaveTextContent('Kiro Bot'))
    fireEvent.click(screen.getByTestId('session-favorite-save'))
    await waitFor(() => expect(server.writes).toEqual([[{ ...LOCAL, agent: 'kirocrew-bot', agent_kind: 'member', project: '' }]]))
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

  it('Save as favorite on a plain New chat saves the default agent, without its per-chat folder', async () => {
    // The server stamps an agent-less chat with the default template (its declared
    // name, not the stem the config spells) and, under a session folder root, a
    // folder of its own; neither was picked.
    const plain = { ...SESSION_ROW, key: 'chat-8', agent: 'kirocrew-agent', project: '/home/dev/sessions/chat-8' }
    const onSave = renderEditor([], undefined, '/settings/chat/sessions?favorite_from=chat-8', false)
    act(() => { renderEditor.store.dispatch(sseSlots([plain] as unknown as Parameters<typeof sseSlots>[0])) })
    const form = await screen.findByTestId('session-favorite-form')
    fireEvent.click(within(form).getByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(server.writes[0]).toEqual([{ ...EMPTY_FAVORITE, model: 'm-large', reasoning_effort: 'xhigh' }])
  })

  it('Save as favorite on a global template keeps the agent and drops the directory', async () => {
    const picked = { ...SESSION_ROW, key: 'chat-9', agent: 'reviewer', agent_kind: 'template', project: '/home/dev/sessions/chat-9' }
    const onSave = renderEditor([], undefined, '/settings/chat/sessions?favorite_from=chat-9', false)
    act(() => { renderEditor.store.dispatch(sseSlots([picked] as unknown as Parameters<typeof sseSlots>[0])) })
    const form = await screen.findByTestId('session-favorite-form')
    fireEvent.click(within(form).getByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(server.writes[0]).toEqual([{ ...EMPTY_FAVORITE, agent: 'reviewer', agent_kind: 'template', model: 'm-large', reasoning_effort: 'xhigh' }])
  })

  it('Save as favorite on a project-only template that shares a Bot\'s name keeps its project', async () => {
    // The roster lists a Bot `kirocrew-bot`; that Bot is not the template of the
    // same name, which only this project declares.
    const local = { ...SESSION_ROW, key: 'chat-10', agent: 'kirocrew-bot', agent_kind: 'template', project: '/work/bots' }
    const onSave = renderEditor([], undefined, '/settings/chat/sessions?favorite_from=chat-10', false)
    act(() => { renderEditor.store.dispatch(sseSlots([local] as unknown as Parameters<typeof sseSlots>[0])) })
    const form = await screen.findByTestId('session-favorite-form')
    fireEvent.click(within(form).getByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(server.writes[0]).toEqual([{ ...EMPTY_FAVORITE, agent: 'kirocrew-bot', agent_kind: 'template', model: 'm-large', reasoning_effort: 'xhigh', project: '/work/bots' }])
  })

  it('Save as favorite on a global template that shares a Bot\'s name drops the directory', async () => {
    // The roster folds the global template `reviewer-bot` under the Bot of that
    // name; the template still runs without this chat's folder.
    const picked = { ...SESSION_ROW, key: 'chat-11', agent: 'reviewer-bot', agent_kind: 'template', project: '/home/dev/sessions/chat-11' }
    const onSave = renderEditor([], undefined, '/settings/chat/sessions?favorite_from=chat-11', false)
    act(() => { renderEditor.store.dispatch(sseSlots([picked] as unknown as Parameters<typeof sseSlots>[0])) })
    const form = await screen.findByTestId('session-favorite-form')
    fireEvent.click(within(form).getByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(server.writes[0]).toEqual([{ ...EMPTY_FAVORITE, agent: 'reviewer-bot', agent_kind: 'template', model: 'm-large', reasoning_effort: 'xhigh' }])
  })

  it('Save as favorite on a project template that shadows a global one keeps its project', async () => {
    // The session runs its project's `shadowed`, not the global spec of that
    // name; without the directory the favorite would start the global one.
    const local = { ...SESSION_ROW, key: 'chat-12', agent: 'shadowed', agent_kind: 'template', project: '/work/shadow' }
    const onSave = renderEditor([], undefined, '/settings/chat/sessions?favorite_from=chat-12', false)
    act(() => { renderEditor.store.dispatch(sseSlots([local] as unknown as Parameters<typeof sseSlots>[0])) })
    const form = await screen.findByTestId('session-favorite-form')
    fireEvent.click(within(form).getByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(server.writes[0]).toEqual([{ ...EMPTY_FAVORITE, agent: 'shadowed', agent_kind: 'template', model: 'm-large', reasoning_effort: 'xhigh', project: '/work/shadow' }])
    // Read for that session by its key.
    expect(useAgents).toHaveBeenCalledWith(0, 'chat-12')
  })

  it('Save as favorite saves the project the catalog was listed for, not an older slot row', async () => {
    // The session just moved to /work/shadow-b and the store still holds /work/a:
    // the catalog's verdict is about /work/shadow-b, so that is the directory saved.
    const moved = { ...SESSION_ROW, key: 'chat-13', agent: 'shadowed', agent_kind: 'template', project: '/work/a' }
    const onSave = renderEditor([], undefined, '/settings/chat/sessions?favorite_from=chat-13', false)
    roster.sourceFor = () => ({ agent: 'shadowed', agent_kind: 'template', project: '/work/shadow-b' })
    act(() => { renderEditor.store.dispatch(sseSlots([moved] as unknown as Parameters<typeof sseSlots>[0])) })
    const form = await screen.findByTestId('session-favorite-form')
    fireEvent.click(within(form).getByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(server.writes[0]).toEqual([{ ...EMPTY_FAVORITE, agent: 'shadowed', agent_kind: 'template', model: 'm-large', reasoning_effort: 'xhigh', project: '/work/shadow-b' }])
  })

  it('Save as favorite saves the agent the catalog was listed for, with its project, when the chat moved since', async () => {
    // The catalog was read while the chat ran its project's `shadowed` in
    // /work/shadow; the chat has since switched to the global `reviewer-bot` in
    // /work/other. The favorite keeps the binding that answer classified.
    const switched = { ...SESSION_ROW, key: 'chat-14', agent: 'reviewer-bot', agent_kind: 'template', project: '/work/other' }
    const onSave = renderEditor([], undefined, '/settings/chat/sessions?favorite_from=chat-14', false)
    roster.sourceFor = () => ({ agent: 'shadowed', agent_kind: 'template', project: '/work/shadow' })
    act(() => { renderEditor.store.dispatch(sseSlots([switched] as unknown as Parameters<typeof sseSlots>[0])) })
    const form = await screen.findByTestId('session-favorite-form')
    fireEvent.click(within(form).getByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(server.writes[0]).toEqual([{ ...EMPTY_FAVORITE, agent: 'shadowed', agent_kind: 'template', model: 'm-large', reasoning_effort: 'xhigh', project: '/work/shadow' }])
  })

  it('Save as favorite saves no project when the catalog names no binding', async () => {
    const local = { ...SESSION_ROW, key: 'chat-15', agent: 'shadowed', agent_kind: 'template', project: '/work/shadow' }
    const onSave = renderEditor([], undefined, '/settings/chat/sessions?favorite_from=chat-15', false)
    roster.sourceFor = () => null
    act(() => { renderEditor.store.dispatch(sseSlots([local] as unknown as Parameters<typeof sseSlots>[0])) })
    const form = await screen.findByTestId('session-favorite-form')
    fireEvent.click(within(form).getByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(server.writes[0]).toEqual([{ ...EMPTY_FAVORITE, agent: 'shadowed', agent_kind: 'template', model: 'm-large', reasoning_effort: 'xhigh' }])
  })

  it("a link to another session while the list loads prefills from that session's own catalog", async () => {
    // A and B both run their project's `shadowed`, in different directories.
    const a = { ...SESSION_ROW, key: 'chat-a', agent: 'shadowed', agent_kind: 'template', project: '/work/a' }
    const b = { ...SESSION_ROW, key: 'chat-b', agent: 'shadowed', agent_kind: 'template', project: '/work/b' }
    const onSave = renderEditor([], undefined, '/settings/chat/sessions?favorite_from=chat-a', true, true)
    act(() => { renderEditor.store.dispatch(sseSlots([a, b] as unknown as Parameters<typeof sseSlots>[0])) })
    act(() => { navigateTo('/settings/chat/sessions?favorite_from=chat-b') })
    await waitFor(() => expect(lastSearch).toBe('?favorite_from=chat-b'))
    renderEditor.relist([])
    const form = await screen.findByTestId('session-favorite-form')
    fireEvent.click(within(form).getByTestId('session-favorite-save'))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(server.writes[0]).toEqual([{ ...EMPTY_FAVORITE, agent: 'shadowed', agent_kind: 'template', model: 'm-large', reasoning_effort: 'xhigh', project: '/work/b' }])
  })

  it('Save as favorite on a full list drops the link without reading the catalog or default agent', async () => {
    const full = Array.from({ length: SESSION_FAVORITES_MAX }, (_, i) => ({ ...BOT, label: `Favorite ${i + 1}` }))
    renderEditor(full, undefined, '/settings/chat/sessions?highlight=chat.favorite-sessions&favorite_from=chat-7')
    await waitFor(() => expect(lastSearch).toBe('?highlight=chat.favorite-sessions'))
    expect(useAgents).not.toHaveBeenCalled()
    expect(api.defaultAgent).not.toHaveBeenCalled()
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.queryByTestId('session-favorite-form')).toBeNull()
    expect(screen.getByTestId('session-favorite-add')).toBeDisabled()
    expect(screen.getByText(`At most ${SESSION_FAVORITES_MAX} favorites. Remove one to add another.`)).toBeInTheDocument()
  })

  it('Save as favorite opened before the saved list loads waits for it, then sees it is full', async () => {
    const full = Array.from({ length: SESSION_FAVORITES_MAX }, (_, i) => ({ ...BOT, label: `Favorite ${i + 1}` }))
    renderEditor(full, undefined, '/settings/chat/sessions?favorite_from=chat-7', true, true)
    // Even a cached full list is provisional while the config read is outstanding.
    renderEditor.relist(full, false)
    expect(screen.queryByTestId('session-favorite-form')).toBeNull()
    expect(lastSearch).toBe('?favorite_from=chat-7')
    renderEditor.relist(full)
    await waitFor(() => expect(lastSearch).toBe(''))
    expect(screen.queryByTestId('session-favorite-form')).toBeNull()
    expect(screen.getByTestId('session-favorite-add')).toBeDisabled()
  })

  it('a refused save keeps the draft and says why', async () => {
    const onSave = vi.fn().mockRejectedValue(new Error('session_favorites must be a list; invalid: 0.model'))
    renderEditor([], onSave, '/settings/chat/sessions?favorite_from=chat-7')
    fireEvent.click(await screen.findByTestId('session-favorite-save'))
    expect(await screen.findByText(/invalid: 0\.model/)).toBeInTheDocument()
    expect(screen.getByTestId('session-favorite-form')).toBeInTheDocument()
  })
})
