/**
 * Reopening a chat must land on the tab that chat was left on.
 *
 * Two stores decide what the side panel shows, and they are not the same thing:
 *  - the tab strip (`usePanelTabs`) owns FOCUS and persists it per chat — this
 *    is what the user actually manipulates by clicking a tab chip;
 *  - `chat.activityTab` is a REQUEST channel written only by `openActivityToTab`
 *    (a slash command, a sub-agent / workflow card, a keyboard shortcut).
 *
 * A chat switch restores the incoming chat's cached `activityTab` (Files when it
 * has none), so bridging that value CHANGE into the strip force-focused Files —
 * or whatever view was last requested in that chat — over the tab the strip had
 * remembered. These tests pin the request counter that separates the two, and
 * the two ways the bridge must still fire. A chat page that mounts skips the
 * request count it finds, so a run opened from another page (Open run) puts
 * its tab in the chat's strip itself.
 */
import type { ReactElement } from 'react'
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { fireEvent, render, renderHook, act, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { createTestStore } from './helpers'
import { kasRow } from './kasFixtures'
import { ThemeProvider } from '../hooks/useTheme'
import { __resetPanelTabs, openPanelView, usePanelTabs } from '../hooks/usePanelTabs'
import { modelsQueryKey } from '../hooks/useAvailableModels'
import { switchSlot, openActivityToTab, openActivityPanel } from '../store/chatSlice'
import { useOpenChat } from '../hooks/useOpenChat'
import { useOpenRunInChat } from '../components/workflows/kas/KasRunView'

vi.mock('react-virtuoso', () => ({ Virtuoso: () => null }))
vi.mock('../components/ChatInput', () => ({ default: () => null }))
vi.mock('../components/WelcomeView', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/MarkdownRenderer', () => ({ default: () => null }))
vi.mock('../components/TypewriterText', () => ({ default: () => null }))
vi.mock('../components/OverlayDrawer', () => ({ default: () => null }))
vi.mock('../components/AgentDropdownList', () => ({ default: () => null }))
vi.mock('../components/ModelDropdownList', () => ({ default: () => null }))
vi.mock('../components/InfoTip', () => ({ default: () => null }))
vi.mock('../components/SegmentedControl', () => ({ default: () => null }))
vi.mock('../pages/chat/CollapsibleToolGroup', () => ({ default: () => null }))
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../pages/chat/SessionColorPicker', () => ({ default: () => null }))
vi.mock('../pages/chat', () => ({ ChatFooter: () => null, AssistantMessage: () => null, McpInfoButton: () => null }))
vi.mock('../pages/ChatSidebar', () => ({ default: () => null, SIDEBAR_MIN: 200, SIDEBAR_MAX: 500 }))
vi.mock('../pages/chat/ChatSettings', () => ({ loadChatConfig: () => ({ contentWidth: 'compact' }), CONTENT_WIDTH: { compact: { messages: '800px', input: '816px' }, comfortable: { messages: '84%', input: '85%' }, full: { messages: '92%', input: '93%' } } }))
// The strip's focus is the assertion target, so the panel itself is stubbed —
// including `syncPinned`, which lives in the real component and would add the
// pinned views this test does not need.
vi.mock('../pages/chat/SidePanel', () => ({
  default: () => <div data-testid="side-panel" />,
  SIDE_PANEL_MIN_W: 320,
  SIDE_PANEL_RESERVED_W: 560,
  CHAT_PANE_MIN_W: 320,
  sidePanelFillWidth: () => undefined,
}))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: null }) }))
vi.mock('../hooks/useFilteredDropdown', () => ({ useFilteredDropdown: () => ({ filtered: [], query: '', setQuery: vi.fn(), selectedIndex: 0, setSelectedIndex: vi.fn(), onKeyDown: vi.fn() }) }))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))
vi.mock('../api/client', () => ({
  api: Object.fromEntries(
    ['sessions', 'chatSlotDetail', 'createChatSlot', 'deleteChatSlot', 'resumeChatSlot',
     'deleteSession', 'agentDetail', 'approveChatSlot', 'chatSlotAgent', 'chatSlotModel',
     'chatSlotWorkspace', 'models', 'planFromChat', 'renameSlot',
     'resolveApproval', 'screenshot', 'slackChannels', 'slackLink', 'spawnList',
     'stopChatSlot', 'uploadFiles', 'voiceSynthesize', 'workspaces', 'chatSlots',
     'notifications', 'status', 'generateTitle', 'dashboardConfig'].map(k => [k, vi.fn().mockResolvedValue(
      k === 'chatSlotDetail' ? { messages: [], has_more: false, total: 0 } : {}
    )])
  ),
}))
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})
globalThis.fetch = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({}) }) as unknown as typeof fetch
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

import ChatPage from '../pages/ChatPage'

async function renderChat(store: ReturnType<typeof createTestStore>) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const view = render(
    <QueryClientProvider client={queryClient}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/chat']}>
            <Routes><Route path="/chat/:slug?" element={<ChatPage />} /></Routes>
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  // The page's model-list read answers `{}`: the adapter flags the list degraded and the page re-renders,
  // after render()'s own act() has returned. Wait for that read (mount -> models read -> degraded flag),
  // so the flip lands before the test dispatches.
  await waitFor(
    () => expect(queryClient.getQueryState(modelsQueryKey('acp'))?.status).toBe('success'),
    { timeout: 5000 },
  )
  return view
}

/** Render `page` on another route (`/projects`), with the chat page one
 *  navigation away, as the Task Runner and Customize are. */
function renderFromOtherPage(store: ReturnType<typeof createTestStore>, page: ReactElement): QueryClient {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/projects']}>
            <Routes>
              <Route path="/projects" element={page} />
              <Route path="/chat/:slug?" element={<ChatPage />} />
            </Routes>
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return queryClient
}

/** The chat page has mounted and settled once its model-list read answers (see `renderChat`). */
async function chatPageSettled(queryClient: QueryClient): Promise<void> {
  await waitFor(
    () => expect(queryClient.getQueryState(modelsQueryKey('acp'))?.status).toBe('success'),
    { timeout: 5000 },
  )
}

describe('ChatPage — side panel focus survives a chat switch', () => {
  beforeEach(() => {
    Object.defineProperty(window, 'innerWidth', { writable: true, configurable: true, value: 1400 })
    localStorage.clear()
    __resetPanelTabs()
  })

  it('reopens a chat on the tab the user left it on, not the last requested view', async () => {
    const store = createTestStore()
    await renderChat(store)
    const stripA = renderHook(() => usePanelTabs('slot-a'))
    const stripB = renderHook(() => usePanelTabs('slot-b'))

    // Chat A: a sub-agent card opens the panel straight to Subagents.
    act(() => { store.dispatch(switchSlot.pending('r1', 'slot-a')) })
    act(() => { store.dispatch(openActivityToTab('subagents')) })
    expect(stripA.result.current.activeId).toBe('subagents')

    // Chat B: panel open, and the user is looking at Changes.
    act(() => { store.dispatch(switchSlot.pending('r2', 'slot-b')) })
    act(() => { store.dispatch(openActivityPanel()) })
    act(() => { stripB.result.current.openView('changes') })
    expect(stripB.result.current.activeId).toBe('changes')

    // Away and back. Leaving B caches its activityTab as the restore default
    // (Files) and returning restores it, so a value-keyed bridge fired here and
    // pulled focus off Changes onto Files.
    act(() => { store.dispatch(switchSlot.pending('r3', 'slot-a')) })
    act(() => { store.dispatch(switchSlot.pending('r4', 'slot-b')) })

    expect(store.getState().chat.activityOpen).toBe(true)
    expect(stripB.result.current.activeId).toBe('changes')
  })

  it('still honours a deliberate view request after the switch', async () => {
    const store = createTestStore()
    await renderChat(store)
    const strip = renderHook(() => usePanelTabs('slot-b'))

    act(() => { store.dispatch(switchSlot.pending('r1', 'slot-b')) })
    act(() => { store.dispatch(openActivityToTab('changes')) })
    expect(strip.result.current.activeId).toBe('changes')

    act(() => { store.dispatch(openActivityToTab('workflows')) })
    expect(strip.result.current.activeId).toBe('workflows')
  })

  it("opens a run from another page on its chat's Workflows tab, over the tab the chat was left on", async () => {
    // Given: chat slot-b was left on its Git tab, and the person is on the Task Runner page
    const store = createTestStore()
    openPanelView('slot-b', 'git')
    function OpenRun() {
      const open = useOpenRunInChat()(kasRow({ workflowId: 'wf-1', slotKey: 'slot-b' }))
      return <button type="button" onClick={() => open?.()}>Open run</button>
    }
    const queryClient = renderFromOtherPage(store, <OpenRun />)
    const strip = renderHook(() => usePanelTabs('slot-b'))
    // When: the person presses a run's Open run, which leaves for the chat page
    fireEvent.click(screen.getByRole('button', { name: 'Open run' }))
    await chatPageSettled(queryClient)
    // Then: the chat page shows slot-b with its side panel open on the Workflows tab
    expect(store.getState().chat.activeSlot).toBe('slot-b')
    expect(store.getState().chat.activityOpen).toBe(true)
    expect(strip.result.current.activeId).toBe('workflows')
  })

  it('returns to a chat from another page on the tab it was left on, past a view request made there', async () => {
    // Given: chat slot-b was left on its Git tab, and a view was requested while the person was on another page
    const store = createTestStore()
    openPanelView('slot-b', 'git')
    function OpenChat() {
      const open = useOpenChat()
      return <button type="button" onClick={() => open('slot-b')}>Open chat</button>
    }
    const queryClient = renderFromOtherPage(store, <OpenChat />)
    const strip = renderHook(() => usePanelTabs('slot-b'))
    act(() => { store.dispatch(openActivityToTab('changes')) })
    // When: the person opens the chat by a link that asks for no tab
    fireEvent.click(screen.getByRole('button', { name: 'Open chat' }))
    await chatPageSettled(queryClient)
    // Then: the chat's side panel shows the tab it was left on
    expect(store.getState().chat.activeSlot).toBe('slot-b')
    expect(strip.result.current.activeId).toBe('git')
  })

  it('re-focuses a view requested twice with a strip click in between', async () => {
    // The counter, not the tab value, is the trigger — so a card asking for the
    // view it already asked for still pulls focus back after the user has
    // clicked away in the strip.
    const store = createTestStore()
    await renderChat(store)
    const strip = renderHook(() => usePanelTabs('slot-b'))

    act(() => { store.dispatch(switchSlot.pending('r1', 'slot-b')) })
    act(() => { store.dispatch(openActivityToTab('subagents')) })
    act(() => { strip.result.current.openView('changes') })
    expect(strip.result.current.activeId).toBe('changes')

    act(() => { store.dispatch(openActivityToTab('subagents')) })
    expect(strip.result.current.activeId).toBe('subagents')
  })
})
