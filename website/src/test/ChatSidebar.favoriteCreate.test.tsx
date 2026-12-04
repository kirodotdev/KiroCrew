/**
 * "New chat with favorite" in the create-button caret menu: a saved favorite
 * (`dashboard.session_favorites`) starts a New chat with its own agent, model,
 * reasoning effort and memory mode, all riding the CREATE call so the first
 * turn already runs on them.
 *
 * Load-bearing assertions:
 *   (1) the row is always there, so the feature can be found: with no favorite
 *       saved its only entry is "Add a favorite…", which opens the favorites
 *       window with a new favorite's form, and with favorites "Manage
 *       favorites…" opens the same window on its list;
 *   (2) on desktop the row is a sub-trigger below the divider, right after
 *       New temporary chat, so New chat and New folder stay the two everyday
 *       rows above it;
 *   (3) a pick creates with the favorite's fields in the create's arguments;
 *   (4) a favorite whose model was picked on another harness is disabled and
 *       says why, so it can not start a chat on a model that harness lacks.
 *
 * Radix DropdownMenu cannot be opened by mouse in jsdom (needs PointerEvent),
 * so the trigger is activated by keyboard; the phone layout lists the rows
 * inline, which is where the picks are exercised.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'

// Render framer-motion elements as plain DOM because jsdom cannot run projection.
vi.mock('framer-motion', async () => {
  const React = await import('react')
  const FRAMER_PROPS = new Set([
    'layout', 'layoutId', 'layoutScroll', 'initial', 'animate', 'exit',
    'transition', 'variants', 'whileHover', 'whileTap', 'whileInView',
    'drag', 'dragConstraints', 'dragElastic', 'onAnimationComplete',
  ])
  const make = (tag: string) =>
    React.forwardRef((props: Record<string, unknown>, ref: React.Ref<unknown>) => {
      const clean: Record<string, unknown> = {}
      for (const k of Object.keys(props)) {
        if (k === 'children') continue
        if (k === 'layoutId') { clean['data-layout-id'] = props[k]; continue }
        if (FRAMER_PROPS.has(k)) continue
        clean[k] = props[k]
      }
      return React.createElement(tag, { ...clean, ref }, props.children as React.ReactNode)
    })
  // One component per tag: a fresh type on every read would remount the subtree.
  const byTag = new Map<string, ReturnType<typeof make>>()
  const motion = new Proxy({}, {
    get: (_t, tag: string) => {
      if (!byTag.has(tag)) byTag.set(tag, make(tag))
      return byTag.get(tag)
    },
  })
  return {
    motion,
    AnimatePresence: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
    LayoutGroup: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
  }
})

vi.mock('../components/ProjectPicker', () => ({ default: () => null }))

// A mutable box so a test can flip the config between renders.
const cfg = vi.hoisted(() => ({ value: { tagColumnsEnabled: false, confirmCloseSession: false } as Record<string, unknown> }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => cfg.value,
  saveChatConfig: vi.fn(),
}))

const mocks = vi.hoisted(() => ({ createChatSlot: vi.fn(), chatFolders: vi.fn(), dashboardConfig: vi.fn(), kirocrewConfig: vi.fn() }))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy(mocks as Record<string, unknown>, {
    get: (target, prop: string) => (prop in target ? target[prop] : vi.fn().mockResolvedValue([])),
  }),
}))

/* `useIsMobile` resolves its media query at MODULE LOAD, so a matchMedia stub
   installed in this file's body would land after the hoisted import. Mocking the
   hook itself is both deterministic and flippable per test. Default is DESKTOP,
   so the flyout tests below read exactly as they did before the phone branch
   existed. */
const mobile = vi.hoisted(() => ({ value: false }))
vi.mock('../hooks/useIsMobile', () => ({
  MOBILE_BREAKPOINT: 768,
  useIsMobile: () => mobile.value,
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})

import ChatSidebar from '../pages/ChatSidebar'

const DEFAULT_AGENT = 'kirocrew'
// api.createChatSlot(name, agent, model, mode, memory_mode, title, artifact, folder_id,
//   agent_kind, no_session_folder, app_agent_owner, default_folder, project_from_slot,
//   start_mode_default, project, previous_slot, reasoning_effort)
const ARG_AGENT = 1
const ARG_MODEL = 2
const ARG_MEMORY_MODE = 4
const ARG_AGENT_KIND = 8
const ARG_EFFORT = 16

const BOT = { label: '', agent: 'kirocrew-bot', agent_kind: 'member', model: 'm-large', reasoning_effort: 'high', memory_mode: 'persistent', backend: 'kas' }
const TEMPORARY = { label: 'Quick question', agent: 'kirocrew-agent', agent_kind: 'template', model: 'm-small', reasoning_effort: '', memory_mode: 'temporary', backend: 'kas' }
const OTHER_HARNESS = { ...BOT, backend: 'claude' }

function renderSidebar(favorites: unknown[]) {
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots: [], approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: { activeSlot: null } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], [])
  qc.setQueryData(['dashboardConfig'], { session_favorites: favorites })
  qc.setQueryData(['kirocrewConfig'], { agent: { acp_backend: 'kas' } })
  mocks.chatFolders.mockResolvedValue([])
  mocks.dashboardConfig.mockResolvedValue({ session_favorites: favorites })
  mocks.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' } })
  return render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={[]} activeSlot={null} unreadSlots={[]}
              history={[]} historyHasMore={false} defaultAgent={DEFAULT_AGENT} installedAgents={[]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
}

function openCreateMenu() {
  fireEvent.keyDown(screen.getByLabelText('More create options'), { key: 'Enter' })
}

beforeEach(() => {
  localStorage.clear()
  mobile.value = false
  cfg.value = { tagColumnsEnabled: false, confirmCloseSession: false }
  mocks.createChatSlot.mockResolvedValue({ key: 'chat-new-1' })
})
afterEach(() => vi.clearAllMocks())

describe('create-button caret menu: New chat with favorite', () => {
  it('with no favorite saved, offers only Add a favorite, which opens the form in a window', async () => {
    mobile.value = true
    renderSidebar([])
    openCreateMenu()
    expect(await screen.findByTestId('new-chat-with-favorite-caption')).toHaveTextContent('New chat with favorite')
    expect(screen.queryByTestId('new-chat-with-favorite-0')).toBeNull()
    expect(screen.queryByTestId('manage-session-favorites')).toBeNull()
    fireEvent.click(screen.getByTestId('add-session-favorite'))
    const dialog = await screen.findByTestId('session-favorites-dialog')
    expect(within(dialog).getByTestId('session-favorite-form')).toBeInTheDocument()
  })

  it('is listed on desktop even with no favorite saved', async () => {
    renderSidebar([])
    openCreateMenu()
    expect(await screen.findByTestId('new-chat-with-favorite')).toHaveTextContent('New chat with favorite')
  })

  it('Manage favorites opens the window on the saved list', async () => {
    mobile.value = true
    renderSidebar([BOT, TEMPORARY])
    openCreateMenu()
    fireEvent.click(await screen.findByTestId('manage-session-favorites'))
    const dialog = await screen.findByTestId('session-favorites-dialog')
    expect(within(dialog).getByTestId('session-favorite-1')).toHaveTextContent('Quick question')
    expect(within(dialog).queryByTestId('session-favorite-form')).toBeNull()
  })

  it('sits below the divider, right after New temporary chat, on desktop', async () => {
    renderSidebar([BOT])
    openCreateMenu()
    const trigger = await screen.findByTestId('new-chat-with-favorite')
    expect(trigger).toHaveTextContent('New chat with favorite')
    const items = within(trigger.closest('[role="menu"]') as HTMLElement).getAllByRole('menuitem')
    const names = items.map(el => el.textContent ?? '')
    const at = names.findIndex(n => n.includes('New chat with favorite'))
    expect(names[at - 1]).toContain('New temporary chat')
    expect(names.findIndex(n => n.includes('New folder'))).toBeLessThan(at)
  })

  it("a pick creates with the favorite's agent, model, effort and memory mode", async () => {
    mobile.value = true
    renderSidebar([BOT, TEMPORARY])
    openCreateMenu()
    expect(await screen.findByTestId('new-chat-with-favorite-caption')).toHaveTextContent('New chat with favorite')
    fireEvent.click(screen.getByTestId('new-chat-with-favorite-1'))
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalledTimes(1))
    const call = mocks.createChatSlot.mock.calls[0]
    expect(call[ARG_AGENT]).toBe('kirocrew-agent')
    expect(call[ARG_AGENT_KIND]).toBe('template')
    expect(call[ARG_MODEL]).toBe('m-small')
    expect(call[ARG_MEMORY_MODE]).toBe('temporary')
    expect(call[ARG_EFFORT]).toBeUndefined()
  })

  it('a favorite with an effort sends it on the create', async () => {
    mobile.value = true
    renderSidebar([BOT])
    openCreateMenu()
    fireEvent.click(await screen.findByTestId('new-chat-with-favorite-0'))
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalledTimes(1))
    const call = mocks.createChatSlot.mock.calls[0]
    expect(call[ARG_AGENT]).toBe('kirocrew-bot')
    expect(call[ARG_AGENT_KIND]).toBe('member')
    expect(call[ARG_EFFORT]).toBe('high')
  })

  it('shows a label and, under it, what the favorite starts', async () => {
    mobile.value = true
    renderSidebar([TEMPORARY])
    openCreateMenu()
    const row = await screen.findByTestId('new-chat-with-favorite-0')
    expect(row).toHaveTextContent('Quick question')
    expect(row).toHaveTextContent('kirocrew-agent · m-small · Temporary')
  })

  it('a favorite saved for another harness is disabled and says why', async () => {
    mobile.value = true
    renderSidebar([OTHER_HARNESS])
    openCreateMenu()
    const row = await screen.findByTestId('new-chat-with-favorite-0')
    expect(row).toHaveAttribute('data-disabled')
    expect(screen.getByTestId('new-chat-with-favorite-0-harness')).toHaveTextContent('claude')
    fireEvent.click(row)
    expect(mocks.createChatSlot).not.toHaveBeenCalled()
  })
})
