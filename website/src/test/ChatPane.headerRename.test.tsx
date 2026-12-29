/**
 * Regression test for #9727: a split-view pane header offers the same rename
 * (Pen / inline editor) and regenerate (Sparkles) controls as the single-session
 * header, wired to the SAME api calls for the pane's own slot.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, screen, act, fireEvent, waitFor } from '@testing-library/react'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import { createTestStore } from './helpers'

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 }),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([{ model_name: 'auto', description: 'Models chosen by task' }]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    renameSlot: vi.fn().mockResolvedValue({}),
    generateTitle: vi.fn().mockResolvedValue({ title: 'Generated title' }),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [{ name: 'default' }], defaultAgent: 'default' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }), emitSlotFocused: vi.fn(), endSplitPaneFocus: vi.fn() }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPane from '../components/ChatPane'
import SessionGridView from '../components/SessionGridView'
import { api } from '../api/client'
import { sseSlotTitle, sseSlots } from '../store/dashboardSlice'

const SLOT = 'pane-1'
const TITLE = 'Alpha session'
// The trigger's accessible name is the action plus the title (SessionTitleControl).
const RENAME = `${TITLE} (rename session)`
const REGEN = 'Regenerate title with LLM — the current name can be restored with Undo'

function makeStore() {
  return createTestStore({
    dashboard: {
      status: null, connected: true, slotsLoaded: true,
      slots: [{ key: SLOT, title: TITLE, messages: 0, running: false, mode: '', agent: 'default', model: 'auto', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
      unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
    } as unknown as RootState['dashboard'],
  })
}

function renderPane(pane: { onSessionOpen?: (key: string) => void; onSplitRight?: () => void } = {}, onCollapse?: (key: string, anchorTs?: string, anchorMid?: string, gesture?: boolean) => void) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = makeStore()
  const utils = render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <ThemeProvider>
          <MemoryRouter>
            {onCollapse ? <SessionGridView seedSlot={SLOT} onClose={() => {}} onCollapse={onCollapse} /> : <ChatPane slotKey={SLOT} onRemove={() => {}} {...pane} />}
          </MemoryRouter>
        </ThemeProvider>
      </QueryClientProvider>
    </Provider>,
  )
  return { store, ...utils }
}

const storeTitle = (store: ReturnType<typeof makeStore>) =>
  store.getState().dashboard.slots.find((s) => s.key === SLOT)?.title

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.renameSlot).mockResolvedValue({})
  vi.mocked(api.generateTitle).mockResolvedValue({ title: 'Generated title' })
})

describe('ChatPane header — rename and regenerate controls (#9727)', () => {
  it('renders the title as an editable control with the regenerate button in the pane header', async () => {
    renderPane()
    expect(await screen.findByRole('button', { name: RENAME })).toBeTruthy()
    expect(screen.getByRole('button', { name: REGEN })).toBeTruthy()
    // The bar itself is the hover target that reveals the Pen and Sparkles.
    expect(screen.getByRole('button', { name: RENAME }).closest('.group\\/header')).not.toBeNull()
  })

  it('names an untitled pane "Untitled session", never its key, and opens the editor empty (#20871)', async () => {
    const { store } = renderPane()
    // The slot has no title of its own: its title is its key.
    act(() => { store.dispatch(sseSlotTitle({ key: SLOT, title: SLOT })) })
    const trigger = await screen.findByRole('button', { name: 'Untitled session (rename session)' })
    expect(trigger.textContent).toContain('Untitled session')
    expect(trigger.textContent).not.toContain(SLOT)
    // Rename still targets the key, and starts from an empty draft, so neither
    // the key nor the label is saved as a name.
    fireEvent.click(trigger)
    const input = document.querySelector('[data-pane-title-row] input') as HTMLInputElement | null
    expect(input).not.toBeNull()
    expect(input!.value).toBe('')
  })

  it('click -> inline editor; Enter renames the pane slot through renameSlot and the store', async () => {
    const { store } = renderPane()
    const label = await screen.findByRole('button', { name: RENAME })
    act(() => { fireEvent.click(label) })
    const input = screen.getByDisplayValue(TITLE) as HTMLInputElement
    act(() => { fireEvent.change(input, { target: { value: 'Renamed in pane' } }) })
    act(() => { fireEvent.keyDown(input, { key: 'Enter' }) })
    act(() => { fireEvent.blur(input) })
    expect(api.renameSlot).toHaveBeenCalledWith(SLOT, 'Renamed in pane')
    expect(storeTitle(store)).toBe('Renamed in pane')
    expect(await screen.findByRole('button', { name: 'Renamed in pane (rename session)' })).toBeTruthy()
  })

  it('Escape restores the title without calling the API', async () => {
    const { store } = renderPane()
    act(() => { fireEvent.click(screen.getByText(TITLE)) })
    const input = screen.getByDisplayValue(TITLE) as HTMLInputElement
    act(() => { fireEvent.change(input, { target: { value: 'Abandoned' } }) })
    act(() => { fireEvent.keyDown(input, { key: 'Escape' }) })
    act(() => { fireEvent.blur(input) })
    expect(api.renameSlot).not.toHaveBeenCalled()
    expect(storeTitle(store)).toBe(TITLE)
    expect(await screen.findByText(TITLE)).toBeTruthy()
  })

  it('Sparkles calls generateTitle for the pane slot and applies the returned title', async () => {
    const { store } = renderPane()
    const btn = await screen.findByRole('button', { name: REGEN })
    await act(async () => { fireEvent.click(btn) })
    expect(api.generateTitle).toHaveBeenCalledWith(SLOT)
    await waitFor(() => expect(storeTitle(store)).toBe('Generated title'))
    expect(await screen.findByText('Generated title')).toBeTruthy()
  })

  it('a failed rename re-pulls the server title and shows the in-pane error notice', async () => {
    vi.mocked(api.renameSlot).mockRejectedValueOnce(new Error('offline'))
    vi.mocked(api.chatSlots).mockResolvedValue([{ key: SLOT, title: TITLE, messages: 0, running: false, mode: '', agent: 'default', model: 'auto' }])
    const { store } = renderPane()
    act(() => { fireEvent.click(screen.getByText(TITLE)) })
    const input = screen.getByDisplayValue(TITLE) as HTMLInputElement
    act(() => { fireEvent.change(input, { target: { value: 'Never lands' } }) })
    act(() => { fireEvent.blur(input) })
    const notice = await screen.findByTestId('chat-pane-title-error')
    expect(notice.textContent).toContain("Couldn't rename the session to “Never lands”")
    await waitFor(() => expect(storeTitle(store)).toBe(TITLE))
    expect(await screen.findByRole('button', { name: RENAME })).toBeTruthy()
  })

  it('when the rename AND the recovery re-read both fail, the pane reverts locally and still shows the notice', async () => {
    // Offline / expired auth takes both requests down (#10203): the pane must
    // not keep the refused title on screen, and the failure must stay visible.
    vi.mocked(api.renameSlot).mockRejectedValueOnce(new Error('gateway down'))
    vi.mocked(api.chatSlots).mockRejectedValueOnce(new Error('gateway down'))
    const { store } = renderPane()
    act(() => { fireEvent.click(screen.getByText(TITLE)) })
    const input = screen.getByDisplayValue(TITLE) as HTMLInputElement
    act(() => { fireEvent.change(input, { target: { value: 'Refused offline' } }) })
    act(() => { fireEvent.blur(input) })
    expect(storeTitle(store)).toBe('Refused offline')
    const notice = await screen.findByTestId('chat-pane-title-error')
    expect(notice.textContent).toContain("Couldn't rename the session to “Refused offline”")
    expect(notice.textContent).toContain('gateway down')
    await waitFor(() => expect(storeTitle(store)).toBe(TITLE))
    expect(await screen.findByRole('button', { name: RENAME })).toBeTruthy()
  })

  it('a failed regenerate shows the in-pane error notice and leaves the title unchanged', async () => {
    vi.mocked(api.generateTitle).mockRejectedValueOnce(new Error('llm down'))
    const { store } = renderPane()
    const btn = await screen.findByRole('button', { name: REGEN })
    await act(async () => { fireEvent.click(btn) })
    const notice = await screen.findByTestId('chat-pane-title-error')
    expect(notice.textContent).toContain("Couldn't generate a title")
    expect(notice.textContent).toContain('llm down')
    expect(storeTitle(store)).toBe(TITLE)
    expect(screen.getByText(TITLE)).toBeTruthy()
  })

  it('a new attempt clears the previous failure notice, so a stale error never sits beside the spinner', async () => {
    vi.mocked(api.generateTitle).mockRejectedValueOnce(new Error('llm down'))
    let release: (v: { title: string }) => void = () => {}
    vi.mocked(api.generateTitle).mockImplementationOnce(() => new Promise((resolve) => { release = resolve }))
    renderPane()
    const btn = await screen.findByRole('button', { name: REGEN })
    await act(async () => { fireEvent.click(btn) })
    await screen.findByTestId('chat-pane-title-error')
    // Second attempt: the response is held, so the pane is spinning -- and the
    // old notice is gone as soon as the attempt starts, not when it settles.
    await act(async () => { fireEvent.click(await screen.findByRole('button', { name: REGEN })) })
    expect(screen.queryByTestId('chat-pane-title-error')).toBeNull()
    await act(async () => { release({ title: 'Generated title' }) })
    expect(await screen.findByText('Generated title')).toBeTruthy()
    expect(screen.queryByTestId('chat-pane-title-error')).toBeNull()
  })
})

describe('ChatPane header — split-right control', () => {
  it('names the split chord the keyboard has in its hover text', async () => {
    renderPane({ onSplitRight: () => {} })
    expect((await screen.findByRole('button', { name: 'Split right' })).getAttribute('title')).toBe('Split right (Ctrl+D)')
  })
})

describe('ChatPane header — fork-of tag (#23084)', () => {
  const PARENT = 'chat-parent-1'
  it.each([
    ['an untitled parent (title equals the key)', PARENT, 'Untitled session', `Forked from Untitled session · ${PARENT}`],
    ['a titled parent', 'Parent notes', 'Parent notes', 'Forked from Parent notes'],
  ])('names %s by its label; the hover keeps an untitled key', async (_case, parentTitle, shown, hover) => {
    const { store } = renderPane()
    act(() => {
      store.dispatch(sseSlots([
        { key: SLOT, title: TITLE, messages: 0, running: false, forked_from: `dashboard:${PARENT}` },
        { key: PARENT, title: parentTitle, messages: 2, running: false },
      ] as never))
    })
    const tag = await screen.findByText((_t, el) => el?.tagName === 'SPAN' && (el.textContent ?? '').startsWith('↳'))
    expect(tag.textContent).toBe(`↳ ${shown}`)
    expect(tag.getAttribute('title')).toBe(hover)
  })

  it('keeps the key of a parent missing from the slot list', async () => {
    // A closed parent's title is unknown, so the tag must not call it untitled.
    const { store } = renderPane()
    act(() => {
      store.dispatch(sseSlots([
        { key: SLOT, title: TITLE, messages: 0, running: false, forked_from: `dashboard:${PARENT}` },
      ] as never))
    })
    const tag = await screen.findByText((_t, el) => el?.tagName === 'SPAN' && (el.textContent ?? '').startsWith('↳'))
    expect(tag.textContent).toBe(`↳ ${PARENT}`)
    expect(tag.getAttribute('title')).toBe(`Forked from ${PARENT}`)
  })

  it('opens the parent from the tag when the host can switch sessions', async () => {
    const onSessionOpen = vi.fn()
    const { store } = renderPane({ onSessionOpen })
    act(() => {
      store.dispatch(sseSlots([
        { key: SLOT, title: TITLE, messages: 0, running: false, forked_from: `dashboard:${PARENT}` },
        { key: PARENT, title: 'Parent chat', messages: 2, running: false },
      ] as never))
    })
    const tag = await screen.findByTestId('chat-pane-fork-parent')
    expect(tag.tagName).toBe('BUTTON')
    // Its own group behind a divider, apart from the title control's two buttons.
    expect(tag.parentElement).toBe(screen.getByTestId('chat-pane-fork-parent-group'))
    fireEvent.click(tag)
    expect(onSessionOpen).toHaveBeenCalledWith(PARENT)
  })

  it('opens a channel-bound parent, matched by its linked session key', async () => {
    const onSessionOpen = vi.fn()
    const { store } = renderPane({ onSessionOpen })
    act(() => {
      store.dispatch(sseSlots([
        { key: SLOT, title: TITLE, messages: 0, running: false, forked_from: 'slack:123' },
        { key: 'slack_123', title: 'Slack thread', messages: 2, running: false, linked_session_key: 'slack:123' },
      ] as never))
    })
    const tag = await screen.findByTestId('chat-pane-fork-parent')
    expect(tag.textContent).toBe('↳ Slack thread')
    fireEvent.click(tag)
    expect(onSessionOpen).toHaveBeenCalledWith('slack_123')
  })

  it('keeps a plain tag for a parent the host cannot open', async () => {
    const { store } = renderPane({ onSessionOpen: vi.fn() })
    act(() => {
      store.dispatch(sseSlots([
        { key: SLOT, title: TITLE, messages: 0, running: false, forked_from: `dashboard:${PARENT}` },
      ] as never))
    })
    const tag = await screen.findByText((_t, el) => el?.tagName === 'SPAN' && (el.textContent ?? '').startsWith('↳'))
    expect(tag.textContent).toBe(`↳ ${PARENT}`)
    expect(screen.queryByTestId('chat-pane-fork-parent')).toBeNull()
    expect(screen.queryByTestId('chat-pane-fork-parent-group')).toBeNull()
  })

  it('keeps a plain tag for a crewmate DM parent the Chat page cannot show', async () => {
    const { store } = renderPane({ onSessionOpen: vi.fn() })
    act(() => {
      store.dispatch(sseSlots([
        { key: SLOT, title: TITLE, messages: 0, running: false, mode: '', forked_from: 'dashboard:member-ada' },
        { key: 'member-ada', title: 'Ada', messages: 2, running: false, mode: 'member', surface: 'member' },
      ] as never))
    })
    const tag = await screen.findByText((_t, el) => el?.tagName === 'SPAN' && (el.textContent ?? '').startsWith('↳'))
    expect(tag.textContent).toBe('↳ Ada')
    expect(screen.queryByTestId('chat-pane-fork-parent')).toBeNull()
  })
})

it('opens a split pane fork parent through the grid open path', async () => {
  localStorage.removeItem('mc-split-layouts')
  const onCollapse = vi.fn()
  const { store } = renderPane({}, onCollapse)
  act(() => {
    store.dispatch(sseSlots([
      { key: SLOT, title: TITLE, messages: 0, running: false, forked_from: 'dashboard:parent' },
      { key: 'parent', title: 'Parent notes', messages: 2, running: false },
    ]))
  })
  const tag = await screen.findByText('↳ Parent notes')
  fireEvent.click(tag)
  expect(onCollapse).toHaveBeenCalledWith('parent', undefined, undefined, true)
})
