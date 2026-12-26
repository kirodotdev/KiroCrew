import { StrictMode, useCallback, useEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, renderHook, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { api } from '../api/client'
import { slotEnvironmentQueryKey } from '../components/sessionEnvironmentHooks'
import { __resetPanelTabs, usePanelTabs } from '../hooks/usePanelTabs'
import {
  DEFAULT_PANEL_TOGGLE_BINDINGS,
  PANEL_TOGGLES_SKIPPING_SHELL,
  TERMINAL_PANEL_TOGGLE_IDS,
  TOGGLE_SIDE_TERMINAL_EVENT,
  matchPanelToggleEvent,
} from '../lib/panelToggleShortcuts'
import { useMessageActions } from '../pages/chat/page/messageActions'
import { useAppSelector } from '../store'
import { closeActivityPanel, openActivityPanel } from '../store/chatSlice'
import type { ChatMessage } from '../types'
import { createTestStore } from './helpers'

const killed = vi.hoisted(() => ({ deletes: [] as string[], disposes: [] as string[] }))
// The restored-terminal ruling, driven by the test: while pending, the panel
// hides every terminal tab.
const ruling = vi.hoisted(() => {
  const subs = new Set<() => void>()
  return { pending: false, subs, set(v: boolean) { this.pending = v; subs.forEach(cb => cb()) } }
})
vi.mock('../hooks/usePanelTabs', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/usePanelTabs')>()),
  usePanelTerminalsPending: () => useSyncExternalStore(
    cb => { ruling.subs.add(cb); return () => { ruling.subs.delete(cb) } }, () => ruling.pending),
}))

vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../pages/chat/FilesHomePanel', () => ({ default: () => <div data-testid="gateway-files" /> }))
vi.mock('../pages/chat/RemoteFilesPanel', () => ({ default: () => null }))
vi.mock('../components/DiffPanel', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/ArtifactPanel', () => ({ default: () => null }))
vi.mock('../pages/chat/FolderPanel', () => ({ default: () => null }))
vi.mock('../components/WebPreviewPanel', () => ({ default: () => null }))
vi.mock('../components/McpAppFrame', () => ({ default: () => null }))
vi.mock('../components/LazyCliPanel', () => ({
  default: () => <div data-testid="terminal-body" />,
}))
vi.mock('../components/terminalSessions', () => ({
  disposeTerminalSession: (id: string) => { killed.disposes.push(id) },
  useDeleteTerminalSession: () => ({ mutate: (id: string) => { killed.deletes.push(id) } }),
}))
vi.mock('../utils/terminalRegistry', () => ({
  useTerminalEnabled: () => true,
  useTerminalTitle: () => 'Terminal',
}))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))

import SidePanel, { type SideTerminalAsk } from '../pages/chat/SidePanel'

const SLOT = 'side-terminal-slot'
let ctl: ReturnType<typeof usePanelTabs> | null = null
const clients: QueryClient[] = []

function Harness({ onClose }: { onClose: () => void }) {
  const controller = usePanelTabs(SLOT)
  ctl = controller
  const openView = controller.openView
  useEffect(() => { openView('files') }, [openView])
  return <SidePanel slot={SLOT} projectDir="/gateway/project" tabsCtl={controller} onClose={onClose} onFileSave={async () => {}} />
}

function mount() {
  const onClose = vi.fn()
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  clients.push(client)
  render(<QueryClientProvider client={client}><Provider store={createTestStore()}>
    <Harness onClose={onClose} />
  </Provider></QueryClientProvider>)
  return onClose
}

function pageBase(store: ReturnType<typeof createTestStore>, slot: string) {
  const messages: ChatMessage[] = []
  return {
    dispatch: store.dispatch, navigate: vi.fn(), filteredSlotsRef: { current: [] }, connected: true,
    activeSlot: slot, messages, messagesRef: { current: messages }, slotRunning: false,
    activeSlotRef: { current: slot }, activeSlotRemoteBound: false, showActionError: vi.fn(),
    handleFileOpen: vi.fn(), handleFolderOpen: vi.fn(), sessionTitles: new Map<string, string>(),
    selectSessionTab: vi.fn(), linkPreviewsOn: false, planTaskId: '', setSidebarPinned: vi.fn(),
    sidebarAutoHidden: { current: null }, sidebarWidth: 280, setRegenerating: vi.fn(),
  }
}

function mountMessageActions() {
  const store = createTestStore()
  const base = pageBase(store, SLOT)
  const hook = renderHook(() => {
    ctl = usePanelTabs(SLOT)
    const activityOpen = useAppSelector(s => s.chat.activityOpen)
    useMessageActions({ ...base, tabsCtl: ctl, activityOpen })
    return { activityOpen }
  }, { wrapper: ({ children }: { children: ReactNode }) => <Provider store={store}>{children}</Provider> })
  act(() => { ctl!.openView('files') })
  return hook
}

// The chat page as it runs: its hook and its SidePanel, the panel hidden while
// closed. `slide` stands in for a trackpad slide, which shows the panel before
// it is open.
function PageHarness({ store, slot, slide }: { store: ReturnType<typeof createTestStore>; slot: string; slide: boolean }) {
  const controller = usePanelTabs(slot)
  ctl = controller
  const activityOpen = useAppSelector(s => s.chat.activityOpen)
  const base = useMemo(() => pageBase(store, slot), [store, slot])
  const { sideTerminalAsk, dropSideTerminalAsk } = useMessageActions({ ...base, tabsCtl: controller, activityOpen })
  const openView = controller.openView
  useEffect(() => { openView('files') }, [openView])
  return <SidePanel slot={slot} projectDir="/gateway/project" tabsCtl={controller} onClose={() => store.dispatch(closeActivityPanel())} onFileSave={async () => {}}
    panelHidden={!activityOpen && !slide} sideTerminalAsk={sideTerminalAsk} onSideTerminalAskDone={dropSideTerminalAsk} />
}

function mountPage(slide = false) {
  const store = createTestStore()
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  clients.push(client)
  const tree = (slot: string) => <QueryClientProvider client={client}><Provider store={store}>
    <PageHarness store={store} slot={slot} slide={slide} />
  </Provider></QueryClientProvider>
  const view = render(tree(SLOT))
  return { store, client, showSlot: (slot: string) => view.rerender(tree(slot)) }
}

// The chat page's panel mounting with the ask already set, as the page can mount
// it a render after the press (ChatSidePanels waits for AdoptPaneHost), and with
// the placement already read. StrictMode, as main.tsx renders the app, runs the
// mount effects twice.
function AskedHarness() {
  const controller = usePanelTabs(SLOT)
  ctl = controller
  const [ask, setAsk] = useState<SideTerminalAsk | null>(() => ({ slot: SLOT }))
  const dropAsk = useCallback(() => setAsk(null), [])
  return <SidePanel slot={SLOT} projectDir="/gateway/project" tabsCtl={controller} onClose={() => {}} onFileSave={async () => {}}
    sideTerminalAsk={ask} onSideTerminalAskDone={dropAsk} />
}

function mountAsked() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  clients.push(client)
  client.setQueryData(slotEnvironmentQueryKey(SLOT), { profile: null, profiles: [] })
  render(<StrictMode><QueryClientProvider client={client}><Provider store={createTestStore()}>
    <AskedHarness />
  </Provider></QueryClientProvider></StrictMode>)
}

// Holds every placement read until the test lets it through.
function holdPlacement() {
  let release = () => {}
  const held = new Promise<void>(r => { release = r })
  vi.spyOn(api, 'chatSlotEnvironment').mockImplementation(() => held.then(() => ({ profile: null, profiles: [] })))
  return release
}

const press = () => act(() => { window.dispatchEvent(new Event(TOGGLE_SIDE_TERMINAL_EVENT)) })
const terminals = () => ctl!.tabs.filter(t => t.kind === 'terminal')
const activeKind = () => ctl!.tabs.find(t => t.id === ctl!.activeId)?.kind

beforeEach(() => {
  localStorage.clear(); __resetPanelTabs()
  killed.deletes = []; killed.disposes = []; ruling.pending = false
  vi.spyOn(api, 'listApps').mockResolvedValue([])
  vi.spyOn(api, 'chatSlotEnvironment').mockResolvedValue({ profile: null, profiles: [] })
})
afterEach(() => { cleanup(); clients.splice(0).forEach(c => c.clear()); vi.restoreAllMocks() })

describe('side-terminal shortcut', () => {
  it('ships with no default key, so nothing changes until a user binds it', () => {
    expect(DEFAULT_PANEL_TOGGLE_BINDINGS['side-terminal']).toBeNull()
    expect(matchPanelToggleEvent({ code: 'Backquote', key: '`', metaKey: false, ctrlKey: true, altKey: false, shiftKey: false }, {}, false))
      .toBe('terminal')
    expect(PANEL_TOGGLES_SKIPPING_SHELL.has('side-terminal')).toBe(true)
    expect(TERMINAL_PANEL_TOGGLE_IDS.has('side-terminal')).toBe(true)
  })

  it('first press shows a terminal; second press hides the panel and keeps the shell', async () => {
    const onClose = mount()
    await screen.findByTestId('gateway-files', {}, { timeout: 3000 })
    press()
    await waitFor(() => expect(activeKind()).toBe('terminal'))
    expect(terminals()).toHaveLength(1)
    const sessionId = terminals()[0].sessionId
    press()
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
    expect(terminals().map(t => t.sessionId)).toEqual([sessionId])
    expect(killed.deletes).toEqual([])
    expect(killed.disposes).toEqual([])
  })

  it('focuses the existing terminal instead of opening a second one', async () => {
    mount()
    await screen.findByTestId('gateway-files', {}, { timeout: 3000 })
    press()
    await waitFor(() => expect(activeKind()).toBe('terminal'))
    act(() => { ctl!.setActive('files') })
    press()
    await waitFor(() => expect(activeKind()).toBe('terminal'))
    expect(terminals()).toHaveLength(1)
  })

  it.each([
    { name: 'closed panel with terminals', count: 2, pending: false },
    { name: 'closed panel without terminals', count: 0, pending: false },
    { name: 'closed panel while terminals restore', count: 1, pending: true },
    { name: 'closed panel with no terminals while restoring', count: 0, pending: true },
  ])('$name: the chat page reveals without creating a shell itself', ({ count, pending }) => {
    const { result } = mountMessageActions()
    act(() => {
      for (let i = 0; i < count; i++) ctl!.openTerminal({ cwd: '/gateway/project' })
      ctl!.setActive('files')
      ruling.set(pending)
    })
    const ids = terminals().map(t => t.id)
    expect(result.current.activityOpen).toBe(false)
    press()
    expect(result.current.activityOpen).toBe(true)
    expect(ctl!.activeId).toBe(!pending && count ? ids.at(-1) : 'files')
    expect(terminals().map(t => t.id)).toEqual(ids)
    act(() => { ruling.set(false) })
    expect(ctl!.activeId).toBe(!pending && count ? ids.at(-1) : 'files')
    expect(terminals().map(t => t.id)).toEqual(ids)
  })

  it('skips a withheld local terminal in a remote chat and reaches the workspace terminal', async () => {
    vi.spyOn(api, 'chatSlotEnvironment').mockResolvedValue({
      profile: 'dev', profiles: [{ id: 'dev', name: 'Verified workspace', provider: 'coder', workdir: '/workspace/app' }],
    })
    const onClose = mount()
    act(() => { ctl!.openTerminal({ cwd: '/gateway/project' }) })
    await screen.findByTestId('remote-gateway-terminal-withheld', {}, { timeout: 3000 })
    expect(activeKind()).toBe('terminal')
    press()
    await waitFor(() => expect(ctl!.tabs.find(t => t.id === ctl!.activeId)?.remoteSlot).toBe(SLOT))
    expect(onClose).not.toHaveBeenCalled()
    press()
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
  })

  it('ignores a press while terminals are pending, without replaying it after restoration', async () => {
    mount()
    await screen.findByTestId('gateway-files', {}, { timeout: 3000 })
    press()
    await waitFor(() => expect(activeKind()).toBe('terminal'))
    const ids = terminals().map(t => t.id)
    act(() => { ctl!.setActive('files'); ruling.set(true) })
    press()
    expect(terminals().map(t => t.id)).toEqual(ids)
    expect(ctl!.activeId).toBe('files')
    act(() => { ruling.set(false) })
    expect(ctl!.activeId).toBe('files')
    expect(terminals().map(t => t.id)).toEqual(ids)
  })

  it('closed panel without terminals: one press opens the panel and starts this chat\'s terminal', async () => {
    const { store } = mountPage()
    await waitFor(() => expect(ctl!.activeId).toBe('files'))
    expect(store.getState().chat.activityOpen).toBe(false)
    press()
    await waitFor(() => expect(activeKind()).toBe('terminal'))
    expect(store.getState().chat.activityOpen).toBe(true)
    expect(terminals()).toHaveLength(1)
    expect(terminals()[0].remoteSlot).toBeUndefined()
  })

  it('a later press in the same chat, after its terminal closed, starts a new terminal', async () => {
    const { store } = mountPage()
    await waitFor(() => expect(ctl!.activeId).toBe('files'))
    press()
    await waitFor(() => expect(activeKind()).toBe('terminal'))
    const first = terminals()[0].id
    act(() => { ctl!.closeTab(first); store.dispatch(closeActivityPanel()) })
    expect(terminals()).toEqual([])
    press()
    await waitFor(() => expect(activeKind()).toBe('terminal'))
    expect(terminals()).toHaveLength(1)
    expect(terminals()[0].id).not.toBe(first)
  })

  it('under StrictMode, a panel that mounts with an ask starts one shell, not two', async () => {
    mountAsked()
    await waitFor(() => expect(activeKind()).toBe('terminal'))
    expect(terminals()).toHaveLength(1)
    expect(terminals()[0].remoteSlot).toBeUndefined()
  })

  it.each([
    { name: 'the chat changes', drop: (p: ReturnType<typeof mountPage>) => p.showSlot('side-terminal-other') },
    { name: 'the panel closes', drop: (p: ReturnType<typeof mountPage>) => p.store.dispatch(closeActivityPanel()) },
  ])('drops the closed-panel press when $name before the panel is ready', async ({ drop }) => {
    const release = holdPlacement()
    const page = mountPage()
    await waitFor(() => expect(ctl!.activeId).toBe('files'))
    press()
    expect(page.store.getState().chat.activityOpen).toBe(true)
    act(() => { drop(page) })
    act(() => { page.showSlot(SLOT); page.store.dispatch(openActivityPanel()) })
    await act(async () => { release() })
    await screen.findByTestId('gateway-files', {}, { timeout: 3000 })
    expect(terminals()).toEqual([])
    expect(ctl!.activeId).toBe('files')
  })

  it('drops the closed-panel press when the placement read fails, and starts nothing once it recovers', async () => {
    vi.spyOn(api, 'chatSlotEnvironment').mockRejectedValue(new Error('placement read failed'))
    const page = mountPage()
    await waitFor(() => expect(ctl!.activeId).toBe('files'))
    press()
    expect(page.store.getState().chat.activityOpen).toBe(true)
    await screen.findByText(/Couldn't read where this chat runs/, {}, { timeout: 3000 })
    vi.spyOn(api, 'chatSlotEnvironment').mockResolvedValue({ profile: null, profiles: [] })
    act(() => { screen.getByRole('button', { name: 'Retry' }).click() })
    await screen.findByTestId('gateway-files', {}, { timeout: 3000 })
    expect(terminals()).toEqual([])
  })

  it('a press while terminals restore leaves nothing for the panel to answer later', async () => {
    const page = mountPage()
    await waitFor(() => expect(ctl!.activeId).toBe('files'))
    act(() => { ruling.set(true) })
    press()
    expect(page.store.getState().chat.activityOpen).toBe(true)
    act(() => { ruling.set(false) })
    await screen.findByTestId('gateway-files', {}, { timeout: 3000 })
    expect(terminals()).toEqual([])
  })

  it('a press during a trackpad slide starts one shell, not two', async () => {
    mountPage(true)
    await screen.findByTestId('gateway-files', {}, { timeout: 3000 })
    press()
    await waitFor(() => expect(activeKind()).toBe('terminal'))
    expect(terminals()).toHaveLength(1)
  })
})
