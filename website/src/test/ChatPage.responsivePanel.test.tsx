/**
 * Tests for ChatPage's responsive activity panel behaviors:
 * - auto-collapse when the window shrinks below the panel's space threshold
 * - auto-reopen (with hysteresis) when space returns — only if it was the
 *   auto-collapse that closed it
 * - a manual toggle cancels any pending auto-reopen
 * - portal slot self-healing: if the actbar slot div isn't in the DOM when
 *   ChatPage looks for it, a MutationObserver latches it when it appears
 *   (fixes the mobile->desktop race that stranded the panel inline).
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, renderHook, act, waitFor, screen, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { __resetPanelTabs, usePanelTabs } from '../hooks/usePanelTabs'
import { setSidePanelDock } from '../hooks/useSidePanelDock'
import { switchSlot, toggleActivity } from '../store/chatSlice'
import { paneCovered } from '../hooks/paneVisibility'
import { closeCrewWindow, openCrewWindow } from '../pages/chat/crew-window/crewWindowStore'
import { setRailWidth, __resetRailWidth } from '../hooks/useRailWidth'

// --- Stub child components (same scaffold as ChatPage.embedded test) ---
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
vi.mock('../pages/chat/crew-window/CrewChatWindow', () => ({ default: () => <div data-testid="crew-chat-window" /> }))
vi.mock('../pages/chat', () => ({ ChatFooter: () => null, AssistantMessage: () => null, McpInfoButton: () => null }))
vi.mock('../pages/ChatSidebar', () => ({ default: () => null, SIDEBAR_MIN: 200, SIDEBAR_MAX: 500 }))
vi.mock('../pages/chat/ChatSettings', () => ({ loadChatConfig: () => ({ contentWidth: 'compact' }), CONTENT_WIDTH: { compact: { messages: '800px', input: '816px' }, comfortable: { messages: '84%', input: '85%' }, full: { messages: '92%', input: '93%' } } }))
// SidePanel: stub the component (pulls in xterm etc.) but keep the space
// contract deterministic: threshold = 320 + 560 = 880, reopen at 920.
vi.mock('../pages/chat/SidePanel', () => ({
  default: ({ fillWidth, extraReserveW, onPutPinInComposer, onClose }: { fillWidth?: number; extraReserveW?: number; onPutPinInComposer?: (ts: string) => void; onClose?: () => void }) => (
    <div data-testid="side-panel" data-fill-width={fillWidth ?? ''} data-extra-reserve-w={extraReserveW ?? ''}>
      <button type="button" aria-label="Close panel" data-testid="close-panel" onClick={onClose} />
      {onPutPinInComposer && <button type="button" aria-label="Put in composer" data-testid="put-pin" onClick={() => onPutPinInComposer('pin-ts')} />}
    </div>
  ),
  SIDE_PANEL_MIN_W: 320,
  SIDE_PANEL_RESERVED_W: 560,
  CHAT_PANE_MIN_W: 320,
  // Real arithmetic (the gate under test lives here); only the component is stubbed.
  sidePanelFillWidth: ({ winW, railW, sidebarW, isMobile }: { winW: number; railW: number; sidebarW: number; isMobile: boolean }) => {
    if (isMobile) return Math.max(320, winW)
    const avail = winW - railW - sidebarW
    return avail >= 640 ? undefined : Math.max(320, avail)
  },
}))

// --- Stub hooks ---
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: null }) }))
vi.mock('../hooks/useFilteredDropdown', () => ({ useFilteredDropdown: () => ({ filtered: [], query: '', setQuery: vi.fn(), selectedIndex: 0, setSelectedIndex: vi.fn(), onKeyDown: vi.fn() }) }))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
// useIsMobile reads window.matchMedia at MODULE load, so per-test matchMedia
// stubs can't move it. Mock the hook with a mutable flag instead: desktop
// (false) by default, flipped by the mobile describe below.
let mockIsMobile = false
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => mockIsMobile }))

// --- Stub API ---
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

// --- Browser APIs ---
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
import { api } from '../api/client'

const setWindowWidth = (w: number) => {
  Object.defineProperty(window, 'innerWidth', { writable: true, configurable: true, value: w })
}
const resizeTo = (w: number) => act(() => {
  setWindowWidth(w)
  window.dispatchEvent(new Event('resize'))
})

function renderChat(store = createTestStore()) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const utils = render(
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
  return { store, queryClient, ...utils }
}

describe('ChatPage — pull request panel discovery', () => {
  beforeEach(() => {
    setWindowWidth(1400)
    localStorage.clear()
    __resetPanelTabs()
  })

  it('selects the Changes tab for a detected pull request without opening the panel', async () => {
    const store = createTestStore()
    act(() => {
      store.dispatch(switchSlot.pending('request-pr', 'slot-pr'))
      store.dispatch(switchSlot.fulfilled({
        key: 'slot-pr',
        messages: [{
          role: 'assistant',
          content: 'Review https://github.com/kirodotdev/KiroCrew/pull/119',
          cls: '',
        }],
        running: false,
        hasMore: false,
        total: 1,
        queue: [],
      }, 'request-pr', 'slot-pr'))
    })
    const panelTabs = renderHook(() => usePanelTabs('slot-pr'))

    renderChat(store)

    await waitFor(() => {
      expect(panelTabs.result.current.tabs.map(tab => tab.id)).toEqual(['changes'])
      expect(panelTabs.result.current.activeId).toBe('changes')
    })
    expect(store.getState().chat.activityOpen).toBe(false)
    expect(screen.queryByTestId('side-panel')).not.toBeInTheDocument()

    act(() => { store.dispatch(toggleActivity()) })
    expect(store.getState().chat.activityOpen).toBe(true)
    expect(await screen.findByTestId('side-panel')).toBeInTheDocument()
    expect(screen.queryByTestId('action-error')).toBeNull()
  })
})

describe('ChatPage — activity panel open state is resize-independent', () => {
  beforeEach(() => setWindowWidth(1400))
  afterEach(() => {
    document.getElementById('activity-bar-slot')?.remove()
  })

  it('stays open when the window shrinks below the old 880 space threshold', () => {
    const { store } = renderChat()
    act(() => { store.dispatch(toggleActivity()) })
    expect(store.getState().chat.activityOpen).toBe(true)

    resizeTo(850) // below the 880 space threshold
    expect(store.getState().chat.activityOpen).toBe(true)
    resizeTo(700) // and again below the mobile breakpoint
    expect(store.getState().chat.activityOpen).toBe(true)
  })

  it('does not auto-reopen when space returns', () => {
    const { store } = renderChat()
    resizeTo(850)
    expect(store.getState().chat.activityOpen).toBe(false)

    resizeTo(1000)
    expect(store.getState().chat.activityOpen).toBe(false)
  })

  it('stays closed when the panel asks to close again while it slides out', async () => {
    const { store } = renderChat()
    act(() => { store.dispatch(toggleActivity()) })
    const close = await screen.findByTestId('close-panel')
    fireEvent.click(close)
    expect(store.getState().chat.activityOpen).toBe(false)
    // Still mounted for the slide-out, so its controls can still be pressed.
    expect(close.isConnected).toBe(true)
    fireEvent.click(close)
    expect(store.getState().chat.activityOpen).toBe(false)
  })

  it('does not undo a manual close on a later resize', () => {
    const { store } = renderChat()
    act(() => { store.dispatch(toggleActivity()) })
    act(() => { window.dispatchEvent(new CustomEvent('toggle-activity-panel')) })
    expect(store.getState().chat.activityOpen).toBe(false)

    resizeTo(850)
    resizeTo(1000)
    expect(store.getState().chat.activityOpen).toBe(false)
  })
})

describe('ChatPage — activity slot self-healing', () => {
  beforeEach(() => setWindowWidth(1400))
  afterEach(() => {
    document.getElementById('activity-bar-slot')?.remove()
  })

  it('renders the panel inline when no slot exists, then migrates into a slot that appears later', async () => {
    const { store, container } = renderChat()
    act(() => { store.dispatch(toggleActivity()) })

    // No slot div in the DOM -> inline fallback inside ChatPage's own tree.
    const inline = await screen.findByTestId('side-panel')
    expect(container.contains(inline)).toBe(true)
    expect(screen.queryByTestId('action-error')).toBeNull()

    // The App shell (re)creates the slot — e.g. after a mobile -> desktop
    // crossing where ChatPage's lookup ran before the shell re-rendered.
    // The MutationObserver must latch it and portal the panel there.
    const slot = document.createElement('div')
    slot.id = 'activity-bar-slot'
    act(() => { document.body.appendChild(slot) })

    await waitFor(() => {
      const panel = screen.getByTestId('side-panel')
      expect(slot.contains(panel)).toBe(true)
      expect(screen.queryByTestId('action-error')).toBeNull()
    })
  })

  it('uses the slot directly when it already exists at mount', async () => {
    const slot = document.createElement('div')
    slot.id = 'activity-bar-slot'
    document.body.appendChild(slot)

    const { store } = renderChat()
    act(() => { store.dispatch(toggleActivity()) })

    await waitFor(() => {
      const panel = screen.getByTestId('side-panel')
      expect(slot.contains(panel)).toBe(true)
      const column = panel.closest('[data-testid="side-panel-column"]')
      expect(column).toHaveClass('overflow-visible')
      expect(column).not.toHaveClass('overflow-hidden')
      expect(screen.queryByTestId('action-error')).toBeNull()
    })
  })
})

describe('ChatPage — session-header activity toggle (relocated from the top bar)', () => {
  beforeEach(() => { setWindowWidth(1400); localStorage.clear() })
  afterEach(() => { document.getElementById('activity-bar-slot')?.remove() })

  function renderWithSlot() {
    const store = createTestStore()
    act(() => {
      store.dispatch(switchSlot.pending('req-toggle', 'slot-toggle'))
      store.dispatch(switchSlot.fulfilled({
        key: 'slot-toggle',
        messages: [{ role: 'assistant', content: 'hi', cls: '' }],
        running: false, hasMore: false, total: 1, queue: [],
      }, 'req-toggle', 'slot-toggle'))
    })
    return renderChat(store)
  }

  it('opens the activity panel from the session-header toggle', async () => {
    const { store } = renderWithSlot()
    const btn = await screen.findByLabelText('Open activity panel')
    expect(store.getState().chat.activityOpen).toBe(false)
    fireEvent.click(btn)
    expect(store.getState().chat.activityOpen).toBe(true)
  })

  it('names the toggle in an instant tip on keyboard focus, not a native title', async () => {
    renderWithSlot()
    const btn = await screen.findByLabelText('Open activity panel')
    expect(btn).not.toHaveAttribute('title')
    act(() => { btn.focus() })
    expect(screen.getByRole('tooltip')).toHaveTextContent('Open activity panel')
  })

  it('the toggle\'s tip does not come back stale after a click opens the panel and the panel closes again', async () => {
    const { store } = renderWithSlot()
    const btn = await screen.findByLabelText('Open activity panel')
    fireEvent.mouseEnter(btn)
    await screen.findByRole('tooltip')
    // The click opens the panel, which takes the toggle away under the
    // pointer: no mouseleave ever reaches it.
    fireEvent.click(btn)
    expect(store.getState().chat.activityOpen).toBe(true)
    await waitFor(() => expect(screen.queryByLabelText('Open activity panel')).toBeNull())
    // The side-panel chord closes it; the toggle returns with no tip up.
    act(() => { window.dispatchEvent(new CustomEvent('toggle-activity-panel')) })
    await screen.findByLabelText('Open activity panel')
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('stays live in the 768-880 band that used to disable it, and opens beside the chat', async () => {
    const { store } = renderWithSlot()
    await screen.findByLabelText('Open activity panel')
    resizeTo(800) // below the old 880 space threshold (320 + 560), above mobile (768)

    const btn = await screen.findByLabelText('Open activity panel')
    expect(screen.queryByLabelText('Window too narrow for the activity panel')).not.toBeInTheDocument()
    fireEvent.click(btn)
    expect(store.getState().chat.activityOpen).toBe(true)
  })

  it('stays live at 768 exactly (tablet portrait)', async () => {
    renderWithSlot()
    await screen.findByLabelText('Open activity panel')
    resizeTo(768)
    expect(await screen.findByLabelText('Open activity panel')).toBeInTheDocument()
  })

  it('opens BESIDE the chat on a wide window (no fill width)', async () => {
    // 1400 - rail 236 - sidebar 260 = 904 >= 640
    renderWithSlot()
    fireEvent.click(await screen.findByLabelText('Open activity panel'))
    expect(await screen.findByTestId('side-panel')).toHaveAttribute('data-fill-width', '')
    expect(screen.queryByTestId('action-error')).toBeNull()
    // #23564: beside the chat, the transcript stays on screen.
    expect(paneCovered(document)).toBe(false)
  })

  it('opens FILLING the chat column when the rail + sidebar leave too little', async () => {
    renderWithSlot()
    resizeTo(800) // 800 - 236 - 260 = 304 < 640
    fireEvent.click(await screen.findByLabelText('Open activity panel'))
    expect(await screen.findByTestId('side-panel')).toHaveAttribute('data-fill-width', '320')
    expect(screen.queryByTestId('action-error')).toBeNull()
    // #23564: filling needs no mark. It squeezes the transcript to zero width,
    // which the on-screen backstop sees (its matrix covers that box), and a
    // bottom-docked panel leaves the transcript on screen.
    expect(paneCovered(document)).toBe(false)
  })

  it('Put in composer closes a panel that fills the chat column, and leaves one beside the chat open', async () => {
    const { store } = renderWithSlot()
    fireEvent.click(await screen.findByLabelText('Open activity panel'))
    fireEvent.click(await screen.findByTestId('put-pin'))
    expect(store.getState().chat.activityOpen).toBe(true)
    resizeTo(800) // 800 - 236 - 260 = 304 < 640: the panel fills the chat column
    fireEvent.click(await screen.findByTestId('put-pin'))
    expect(store.getState().chat.activityOpen).toBe(false)
  })

  it('offers no Put in composer in Split View, whose pane composers are not the single-chat draft', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ session_grid: true })
    try {
      renderWithSlot()
      fireEvent.click(await screen.findByLabelText('Open activity panel'))
      expect(await screen.findByTestId('put-pin')).toBeInTheDocument()
      fireEvent.click(await screen.findByLabelText('Enter split view'))
      expect(screen.getByTestId('side-panel')).toBeInTheDocument()
      expect(screen.queryByTestId('put-pin')).toBeNull()
    } finally {
      vi.mocked(api.dashboardConfig).mockResolvedValue({})
    }
  })

  it('offers no Put in composer while a crew window covers the chat and its composer', async () => {
    try {
      renderWithSlot()
      fireEvent.click(await screen.findByLabelText('Open activity panel'))
      expect(await screen.findByTestId('put-pin')).toBeInTheDocument()
      act(() => { openCrewWindow({ instanceId: 'i1', key: 'k1' }) })
      // ChatPaneChrome mounts CrewChatWindow through lazyRetry(() => import(...)): wait out that chunk.
      expect(await screen.findByTestId('crew-chat-window', {}, { timeout: 5000 })).toBeInTheDocument()
      expect(screen.getByTestId('side-panel')).toBeInTheDocument()
      expect(screen.queryByTestId('put-pin')).toBeNull()
    } finally {
      act(() => { closeCrewWindow() })
    }
  })

  it('Put in composer leaves a bottom-docked panel open on a narrow window, where the composer stays on screen', async () => {
    const slot = document.createElement('div') // the shell's panel column; bottom docking lives there
    slot.id = 'activity-bar-slot'
    document.body.appendChild(slot)
    setSidePanelDock('bottom')
    try {
      const { store } = renderWithSlot()
      resizeTo(800)
      fireEvent.click(await screen.findByLabelText('Open activity panel'))
      await waitFor(() => expect(slot.contains(screen.getByTestId('side-panel'))).toBe(true))
      fireEvent.click(screen.getByTestId('put-pin'))
      expect(store.getState().chat.activityOpen).toBe(true)
    } finally {
      act(() => { setSidePanelDock('right') })
    }
  })

  it('switches an already-open panel from beside to fill on resize, without remounting it', async () => {
    renderWithSlot()
    fireEvent.click(await screen.findByLabelText('Open activity panel'))
    const before = await screen.findByTestId('side-panel')
    expect(before).toHaveAttribute('data-fill-width', '')
    expect(screen.queryByTestId('action-error')).toBeNull()

    resizeTo(800)
    const after = await screen.findByTestId('side-panel')
    expect(after).toHaveAttribute('data-fill-width', '320')
    expect(screen.queryByTestId('action-error')).toBeNull()
    // Same DOM node: the mode change must not tear the panel down (live PTYs).
    expect(after).toBe(before)
  })
})

/**
 * A popped-out session (`/popout/chat`) renders no nav rail and no
 * session sidebar. Its shell publishes rail width 0, and the page must not
 * subtract the shared pinned-sidebar width either, or an 832 px pop-out fills
 * the chat column with an unresizable panel. Its title row also carries the
 * same open toggle as the main window.
 */
describe('ChatPage — activity panel in a popped-out session window', () => {
  beforeEach(() => { setWindowWidth(832); localStorage.clear(); setRailWidth(0) })
  afterEach(() => { __resetRailWidth(); document.getElementById('activity-bar-slot')?.remove() })

  function renderPopout() {
    const store = createTestStore()
    act(() => {
      store.dispatch(switchSlot.pending('req-popout', 'slot-popout'))
      store.dispatch(switchSlot.fulfilled({
        key: 'slot-popout',
        messages: [{ role: 'assistant', content: 'hi', cls: '' }],
        running: false, hasMore: false, total: 1, queue: [],
      }, 'req-popout', 'slot-popout'))
    })
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <Provider store={store}>
          <ThemeProvider>
            <MemoryRouter initialEntries={['/popout/chat/slot-popout?sid=slot-popout']}>
              <Routes><Route path="/popout/chat/:slug?" element={<ChatPage embedded embedMode="chat" popout />} /></Routes>
            </MemoryRouter>
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
    return { store }
  }

  it('shows the Open activity panel toggle in the pop-out title row, and it opens the panel', async () => {
    const { store } = renderPopout()
    const btn = await screen.findByLabelText('Open activity panel')
    expect(store.getState().chat.activityOpen).toBe(false)
    fireEvent.click(btn)
    expect(store.getState().chat.activityOpen).toBe(true)
    expect(await screen.findByTestId('side-panel')).toBeInTheDocument()
  })

  it('opens the panel beside the chat with no sidebar reserve, so it stays resizable', async () => {
    const { store } = renderPopout()
    act(() => { store.dispatch(toggleActivity()) })
    const panel = await screen.findByTestId('side-panel')
    // 832 - rail 0 - sidebar 0 = 832 >= 640: beside, not fill.
    expect(panel).toHaveAttribute('data-fill-width', '')
    expect(panel).toHaveAttribute('data-extra-reserve-w', '0')
    expect(screen.queryByTestId('action-error')).toBeNull()
  })
})

/**
 * Mobile: the toggle must NOT be gated on `!isMobile` — a phone still needs a
 * way to open the activity panel, since SidePanel renders full-width there and
 * ChatSidePanels keeps an inline (non-portal) render path specifically for mobile.
 */
describe('ChatPage — activity toggle on mobile', () => {
  beforeEach(() => { mockIsMobile = true; setWindowWidth(390); localStorage.clear() })
  afterEach(() => { mockIsMobile = false })

  function renderWithSlot() {
    const store = createTestStore()
    act(() => {
      store.dispatch(switchSlot.pending('req-mob', 'slot-mob'))
      store.dispatch(switchSlot.fulfilled({
        key: 'slot-mob',
        messages: [{ role: 'assistant', content: 'hi', cls: '' }],
        running: false, hasMore: false, total: 1, queue: [],
      }, 'req-mob', 'slot-mob'))
    })
    return renderChat(store)
  }

  it('renders the toggle at a phone viewport and opens the panel', async () => {
    const { store } = renderWithSlot()
    const btn = await screen.findByLabelText('Open activity panel')
    fireEvent.click(btn)
    expect(store.getState().chat.activityOpen).toBe(true)
    // Mobile has no actbar grid column, so the panel renders inline.
    expect(await screen.findByTestId('side-panel')).toBeInTheDocument()
    expect(screen.queryByTestId('action-error')).toBeNull()
    // #23564: open, it is an opaque overlay over the whole content area, so
    // the transcript under it does not count as on screen.
    await waitFor(() => expect(paneCovered(document)).toBe(true))
  })

  it('does not disable the toggle at widths below the desktop space threshold', async () => {
    renderWithSlot()
    // 390px is far below 880, which would disable it on desktop.
    expect(await screen.findByLabelText('Open activity panel')).toBeInTheDocument()
    expect(screen.queryByLabelText('Window too narrow for the activity panel')).not.toBeInTheDocument()
  })
})

describe('ChatPage — message scroller contains its scroll', () => {
  beforeEach(() => setWindowWidth(1400))

  it('sets overscroll-behavior:contain so wheel deltas never chain to the document', async () => {
    const store = createTestStore()
    act(() => {
      store.dispatch(switchSlot.pending('req-scroll', 'slot-scroll'))
      store.dispatch(switchSlot.fulfilled({
        key: 'slot-scroll',
        messages: [{ role: 'assistant', content: 'hi', cls: '' }],
        running: false, hasMore: false, total: 1, queue: [],
      }, 'req-scroll', 'slot-scroll'))
    })
    renderChat(store)

    const scroller = await screen.findByLabelText('Chat messages')
    // Positive control: the list really is the scroll container under test.
    expect(scroller.style.overflowY).toBe('auto')
    // The guard: without containment, a delta at the top or bottom edge
    // chains to the document and drags the whole app shell.
    expect(scroller.style.overscrollBehavior).toBe('contain')
  })
})


/**
 * Focus mode takes the dashboard header out of flow, and that header's own right
 * inset is the ONLY thing clearing the native caption buttons on Windows and
 * frameless Linux. The side panel's tab strip carries the reserve for the state
 * where IT holds the window's trailing edge — but the reported scenario (#6509)
 * is the panel CLOSED, where the chat title row's trailing group owns that
 * corner and the control that reopens the panel is the one under the buttons.
 *
 * Asserted through the class, not a computed padding: jsdom applies no
 * stylesheet, so index.css owns the width (pinned in App.focusMode.test.tsx) and
 * these tests own which surface opts in. `ml-auto` anchors the match to that
 * group specifically — SidePanel is stubbed in this file, so it cannot supply a
 * second element with the class and make a false positive.
 */
describe('ChatPage — focus-mode caption reserve on the title row', () => {
  beforeEach(() => { setWindowWidth(1400); localStorage.clear(); setSidePanelDock('right') })
  afterEach(() => { document.getElementById('activity-bar-slot')?.remove(); act(() => { setSidePanelDock('right') }) })

  function renderWithSlot() {
    const store = createTestStore()
    act(() => {
      store.dispatch(switchSlot.pending('req-reserve', 'slot-reserve'))
      store.dispatch(switchSlot.fulfilled({
        key: 'slot-reserve',
        messages: [{ role: 'assistant', content: 'hi', cls: '' }],
        running: false, hasMore: false, total: 1, queue: [],
      }, 'req-reserve', 'slot-reserve'))
    })
    return renderChat(store)
  }

  const reserved = () => document.querySelector('.focus-caption-reserve')

  it('reserves the caption strip for the trailing group while the panel is closed', async () => {
    const { store } = renderWithSlot()
    // The reported scenario: closed panel, so the reopen toggle is the control
    // sitting in the caption band.
    const toggle = await screen.findByLabelText('Open activity panel')
    expect(store.getState().chat.activityOpen).toBe(false)

    const group = reserved()
    expect(group, 'title-row trailing group opts into the reserve').not.toBeNull()
    expect(group!.classList.contains('ml-auto')).toBe(true)
    // The covered control is inside the group that got the reserve — the whole
    // point, and what tells this apart from reserving some other surface.
    expect(group!.contains(toggle)).toBe(true)
  })

  it('drops the reserve while the right-docked panel holds that edge', async () => {
    renderWithSlot()
    fireEvent.click(await screen.findByLabelText('Open activity panel'))
    await screen.findByTestId('side-panel')
    expect(screen.queryByTestId('action-error')).toBeNull()

    // The panel is at the window's trailing edge now and carries the reserve on
    // its own strip; padding the title row too would indent it for nothing.
    expect(reserved()).toBeNull()
  })

  it('keeps the reserve while the panel is docked at the bottom', async () => {
    setSidePanelDock('bottom')
    renderWithSlot()
    fireEvent.click(await screen.findByLabelText('Open activity panel'))
    await screen.findByTestId('side-panel')
    expect(screen.queryByTestId('action-error')).toBeNull()

    // Bottom-docked the panel sits under the chat, so the title row still owns
    // the corner even with the panel open.
    const group = reserved()
    expect(group, 'reserve survives an open bottom-docked panel').not.toBeNull()
    expect(group!.classList.contains('ml-auto')).toBe(true)
  })
})

/**
 * #37165: the embedded chat frame (`/embed/chat`) mounts no session sidebar,
 * so the stored sidebar width must not come off the width its activity panel
 * decides beside-or-fill from. A companion chat (`embedMode="chat"` inside the
 * main window, beside the real chrome) keeps the main window's arithmetic.
 */
describe('ChatPage — activity panel in an embedded chat frame', () => {
  beforeEach(() => { localStorage.clear(); __resetRailWidth() })
  afterEach(() => { __resetRailWidth() })

  function renderEmbedded(path: string, routePath: string) {
    const store = createTestStore()
    act(() => {
      store.dispatch(switchSlot.pending('req-embed', 'slot-embed'))
      store.dispatch(switchSlot.fulfilled({
        key: 'slot-embed',
        messages: [{ role: 'assistant', content: 'hi', cls: '' }],
        running: false, hasMore: false, total: 1, queue: [],
      }, 'req-embed', 'slot-embed'))
    })
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <Provider store={store}>
          <ThemeProvider>
            <MemoryRouter initialEntries={[path]}>
              <Routes><Route path={routePath} element={<ChatPage embedded embedMode="chat" noUrlSync />} /></Routes>
            </MemoryRouter>
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
    act(() => { store.dispatch(toggleActivity()) })
    return store
  }

  it('sits the panel beside the chat when the frame itself seats both', async () => {
    // The embed document's shell publishes no rail. 800 >= 640, but 800 minus
    // the default 260px sidebar it never draws would not.
    setWindowWidth(800)
    act(() => { setRailWidth(0) })
    renderEmbedded('/embed/chat', '/embed/chat/:slug?')
    expect(await screen.findByTestId('side-panel')).toHaveAttribute('data-fill-width', '')
  })

  it('keeps the sidebar in the arithmetic for a companion chat in the main window', async () => {
    // 900 - rail 74 - sidebar 260 = 566 < 640: the narrow companion still fills.
    setWindowWidth(900)
    act(() => { setRailWidth(74) })
    renderEmbedded('/apps/papyrus', '/apps/papyrus')
    expect(await screen.findByTestId('side-panel')).toHaveAttribute('data-fill-width', '566')
  })
})
