/**
 * A resize across 768px while a fold is reported keeps the desktop form, so
 * the side panel stays in the shell's column and its app frame is the same
 * node. The fold layout's page behaviour beside it: the sessions-list and
 * side-panel signals, and an embedded page's list width. Uses the real
 * `useIsMobile`.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, act, waitFor, cleanup, renderHook, screen } from '@testing-library/react'
import { useSessionsListOnScreen, useSessionsListClosable, requestSessionsListClose } from '../hooks/useSessionsListOnScreen'
import type { RootState } from '../store'
import { __resetSidePanelMounted, isSidePanelMounted } from '../hooks/sidePanelMounted'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { __resetPanelTabs } from '../hooks/usePanelTabs'
import { switchSlot, sseMcpAppRender } from '../store/chatSlice'
import type { ViewportSegment } from '../hooks/useViewportSegments'

const device = vi.hoisted(() => ({ width: 951, segments: null as null | ViewportSegment[] }))
vi.mock('../hooks/useViewportSegments', async (orig) => ({
  ...(await orig<typeof import('../hooks/useViewportSegments')>()),
  useViewportSegments: () => device.segments,
}))
vi.mock('react-virtuoso', () => ({ Virtuoso: () => null }))
vi.mock('../components/ChatInput', () => ({ default: () => null }))
vi.mock('../components/WelcomeView', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/MarkdownRenderer', () => ({ default: () => null }))
vi.mock('../components/TypewriterText', () => ({ default: () => null }))
// Renders its children while open, as the real drawer does, so the sessions list mounts in the commit that opens it.
vi.mock('../components/OverlayDrawer', () => ({ default: ({ open, children }: { open: boolean; children?: ReactNode }) => (open ? <>{children}</> : null) }))
vi.mock('../components/AgentDropdownList', () => ({ default: () => null }))
vi.mock('../components/ModelDropdownList', () => ({ default: () => null }))
vi.mock('../components/InfoTip', () => ({ default: () => null }))
vi.mock('../components/SegmentedControl', () => ({ default: () => null }))
vi.mock('../pages/chat/CollapsibleToolGroup', () => ({ default: () => null }))
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../pages/chat/SessionColorPicker', () => ({ default: () => null }))
vi.mock('../pages/chat', () => ({ ChatFooter: () => null, AssistantMessage: () => null, McpInfoButton: () => null }))
// The list stands in for ChatSidebar but runs the real useSidebarResize with
// the props the page passes it, so the page's `embedded` and `fillsHost`
// reach the fold lock as in the product. ChatSidebar's own pass-through to the
// hook is pinned in ChatSidebar.foldEmbedded.test.tsx.
vi.mock('../pages/ChatSidebar', async () => {
  const { useSidebarResize } = await import('../pages/chat-sidebar/resize')
  function SessionsList({ onWidthChange, fillsHost, embedded }: { onWidthChange?: (w: number) => void; fillsHost?: boolean; embedded?: boolean }) {
    const r = useSidebarResize({ onWidthChange, onDragChange: undefined, fillsHost, embedded, boardActive: false })
    return (
      <div data-testid="sessions-list-mounted" data-painted-width={r.paintedSidebarWidth}>
        {!r.foldLocked && <div data-testid="sidebar-resize-handle" />}
      </div>
    )
  }
  return { default: SessionsList, SIDEBAR_MIN: 200, SIDEBAR_MAX: 500 }
})
vi.mock('../pages/chat/ChatSettings', () => ({ loadChatConfig: () => ({ contentWidth: 'compact' }), CONTENT_WIDTH: { compact: { messages: '800px', input: '816px' }, comfortable: { messages: '84%', input: '85%' }, full: { messages: '92%', input: '93%' } } }))
vi.mock('../pages/chat/SidePanel', () => ({
  // The app tab's frame stands in for McpAppFrame: one iframe per mounted panel.
  default: ({ tabsCtl }: { tabsCtl: { tabs: { kind: string }[] } }) =>
    tabsCtl.tabs.some(t => t.kind === 'app') ? <iframe data-testid="app-frame" title="app" /> : <div data-testid="side-panel" />,
  SIDE_PANEL_MIN_W: 320, SIDE_PANEL_RESERVED_W: 560, CHAT_PANE_MIN_W: 320,
  sidePanelFillWidth: () => undefined,
}))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: null }) }))
vi.mock('../hooks/useFilteredDropdown', () => ({ useFilteredDropdown: () => ({ filtered: [], query: '', setQuery: vi.fn(), selectedIndex: 0, setSelectedIndex: vi.fn(), onKeyDown: vi.fn() }) }))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../api/client', () => ({
  api: new Proxy({}, {
    get: (_t, k: string) => {
      if (k === 'dashboardConfig') return vi.fn().mockResolvedValue({ mcp_app_panel: true })
      if (k === 'chatSlotDetail') return vi.fn().mockResolvedValue({ messages: [], has_more: false, total: 0 })
      return vi.fn().mockResolvedValue({})
    },
  }),
}))
// A desktop browser with a mouse (no touch-first rule): the width query
// decides unfolded, and the fold query matches while segments are reported.
const listeners = new Set<() => void>()
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    get matches() {
      if (q.includes('viewport-segments')) return device.segments !== null && device.width >= 640
      const max = /max-width:\s*(\d+)px/.exec(q)
      return max ? device.width <= Number(max[1]) : false
    },
    media: q, onchange: null, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: (_t: string, cb: () => void) => { listeners.add(cb) },
    removeEventListener: (_t: string, cb: () => void) => { listeners.delete(cb) },
    dispatchEvent: vi.fn(),
  })),
})
globalThis.fetch = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({}) }) as unknown as typeof fetch
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

import ChatPage from '../pages/ChatPage'

/** Renders the page; the returned `redraw` renders the same tree again, as a
 *  form or segments change would. */
function renderChat(store: ReturnType<typeof createTestStore>, { embedded = false } = {}) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const tree = () => (
    <QueryClientProvider client={queryClient}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter initialEntries={[embedded ? '/apps/demo' : '/chat']}>
            <Routes>
              <Route path="/chat/:slug?" element={<ChatPage />} />
              <Route path="/apps/:name" element={<ChatPage embedded />} />
            </Routes>
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>
  )
  const { rerender, unmount } = render(tree())
  return { redraw: () => rerender(tree()), unmount }
}

/** Opens an MCP App in the side panel and returns its frame. */
async function openAppFrame(store: ReturnType<typeof createTestStore>): Promise<Element | null> {
  act(() => { store.dispatch(switchSlot.pending('r1', 'slot-a')) })
  await act(async () => { await Promise.resolve() })
  act(() => {
    store.dispatch(sseMcpAppRender({
      session_key: 'slot-a', tool_call_id: 'call-1', server: 'aws-mcp', tool: 'visualize',
      html: '<!doctype html><html><body>app</body></html>', csp: null, permissions: null, spool_id: 'spool-1',
    }))
  })
  await waitFor(() => expect(document.querySelector('[data-testid="app-frame"]')).not.toBeNull())
  return document.querySelector('[data-testid="app-frame"]')
}

/** Resizes the window and fires what a real resize fires. */
function resizeTo(width: number) {
  device.width = width
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: width })
  Object.defineProperty(window, 'innerHeight', { configurable: true, value: 600 })
  for (const cb of [...listeners]) cb()
  window.dispatchEvent(new Event('resize'))
}

describe('an MCP App frame across a resize while folded', () => {
  let shellColumn: HTMLElement
  beforeEach(() => {
    localStorage.clear()
    __resetPanelTabs()
    device.segments = null
    resizeTo(951)
    shellColumn = document.createElement('div')
    shellColumn.id = 'activity-bar-slot'
    document.body.appendChild(shellColumn)
  })
  afterEach(() => {
    cleanup()
    __resetSidePanelMounted()
    shellColumn.remove()
    device.segments = null
    resizeTo(1024)
  })

  it('keeps the same iframe node from 951px to 700px and back while the fold holds', async () => {
    const SPLIT = (w: number): ViewportSegment[] => [{ x: 0, width: w / 2 }, { x: w / 2, width: w / 2 }]
    device.segments = SPLIT(951)
    resizeTo(951)
    const store = createTestStore()
    const { redraw } = renderChat(store)
    const frame = await openAppFrame(store)
    expect(frame).not.toBeNull()

    act(() => { device.segments = SPLIT(700); resizeTo(700); redraw() })
    await act(async () => { await Promise.resolve() })
    expect(document.querySelector('[data-testid="app-frame"]')).toBe(frame)

    act(() => { device.segments = SPLIT(951); resizeTo(951); redraw() })
    await act(async () => { await Promise.resolve() })
    expect(document.querySelector('[data-testid="app-frame"]')).toBe(frame)
    expect(frame?.isConnected).toBe(true)
  })

  it('keeps the same iframe node from 700px folded to 951px folded, then laid flat at 951px', async () => {
    const SPLIT = (w: number): ViewportSegment[] => [{ x: 0, width: w / 2 }, { x: w / 2, width: w / 2 }]
    device.segments = SPLIT(700)
    resizeTo(700)
    const store = createTestStore()
    const { redraw } = renderChat(store)
    const frame = await openAppFrame(store)
    expect(frame).not.toBeNull()

    act(() => { device.segments = SPLIT(951); resizeTo(951); redraw() })
    await act(async () => { await Promise.resolve() })
    expect(document.querySelector('[data-testid="app-frame"]')).toBe(frame)

    // Laid flat at 951px: the form is desktop before and after, so the panel stays.
    act(() => { device.segments = null; for (const cb of [...listeners]) cb(); redraw() })
    await act(async () => { await Promise.resolve() })
    expect(document.querySelector('[data-testid="app-frame"]')).toBe(frame)
    expect(frame?.isConnected).toBe(true)
  })

  it('publishes the sessions list as on screen while the page shows it, and clears it on unmount', async () => {
    const flag = renderHook(() => useSessionsListOnScreen())
    const store = createTestStore()
    const { unmount } = renderChat(store)
    await waitFor(() => expect(flag.result.current).toBe(true))
    act(() => { unmount() })
    expect(flag.result.current).toBe(false)
  })

  it('registers a close for the locked rail toggle only while the list has sessions, and that close is saved', async () => {
    const closable = renderHook(() => useSessionsListClosable())
    const flag = renderHook(() => useSessionsListOnScreen())
    // No sessions (slots not loaded yet, or loaded empty): the person's own toggle cannot close the list, so nothing is registered.
    const empty = renderChat(createTestStore())
    await waitFor(() => expect(flag.result.current).toBe(true))
    expect(closable.result.current).toBe(false)
    act(() => { empty.unmount() })
    const defaults = createTestStore().getState()
    const store = createTestStore({ dashboard: { ...defaults.dashboard, slots: [{ key: 's1', title: 's1', messages: 1, running: false, app: '' }] } as unknown as RootState['dashboard'] })
    localStorage.setItem('mc-sidebar-pinned', 'true')
    renderChat(store)
    await waitFor(() => expect(closable.result.current).toBe(true))
    expect(flag.result.current).toBe(true)
    act(() => { expect(requestSessionsListClose()).toBe(true) })
    await waitFor(() => expect(flag.result.current).toBe(false))
    expect(localStorage.getItem('mc-sidebar-pinned')).toBe('false')
  })

  it('an embedded chat page (the app SDK ChatPanel on an /apps page) never publishes its list, so the rail stays free', async () => {
    const flag = renderHook(() => useSessionsListOnScreen())
    const store = createTestStore()
    renderChat(store, { embedded: true })
    // The sync point: SessionsSidebarChrome mounts the list from the same facts sidebarOnScreen reads, so the commit that shows it also runs the publish layout effect.
    // findByTestId waits for the marker to appear; the assertion after it does not depend on elapsed time.
    await screen.findByTestId('sessions-list-mounted')
    expect(flag.result.current).toBe(false)
  })

  it('publishes the panel as mounted from either host, and not mounted with neither', async () => {
    const store = createTestStore()
    // Inline: the phone form at 700px with no fold.
    device.segments = null
    resizeTo(700)
    const first = renderChat(store)
    expect(isSidePanelMounted()).toBe(false)
    await openAppFrame(store)
    expect(document.querySelector('[data-testid="side-panel-inline"]')).not.toBeNull()
    expect(isSidePanelMounted()).toBe(true)
    act(() => { first.unmount() })
    expect(isSidePanelMounted()).toBe(false)
    // Shell column: unfolded at 951px.
    device.segments = null
    resizeTo(951)
    __resetPanelTabs()
    const store2 = createTestStore()
    renderChat(store2)
    expect(isSidePanelMounted()).toBe(false)
    await openAppFrame(store2)
    expect(shellColumn.querySelector('[data-testid="app-frame"]')).not.toBeNull()
    expect(isSidePanelMounted()).toBe(true)
  })

  it('an embedded chat page beside a fold keeps its stored width and the resize handle; the own chat page locks', async () => {
    const SPLIT = (w: number): ViewportSegment[] => [{ x: 0, width: w / 2 }, { x: w / 2, width: w / 2 }]
    device.segments = SPLIT(951)
    resizeTo(951)
    const embeddedPage = renderChat(createTestStore(), { embedded: true })
    const list = await screen.findByTestId('sessions-list-mounted')
    expect(list.getAttribute('data-painted-width')).toBe('260')
    expect(screen.queryByTestId('sidebar-resize-handle')).not.toBeNull()
    act(() => { embeddedPage.unmount() })

    renderChat(createTestStore())
    const own = await screen.findByTestId('sessions-list-mounted')
    // SPLIT(951)'s 475.5px first segment less the 236px expanded rail.
    expect(own.getAttribute('data-painted-width')).toBe('239.5')
    expect(screen.queryByTestId('sidebar-resize-handle')).toBeNull()
  })
})
