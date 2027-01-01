/** The sidebar row of a turn that waits in fair admission offers the machine owner Start now. */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { fireEvent, render, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'
import { __resetGatewayConnectedForTests, setGatewayConnected } from '../utils/errorReport'

// Render framer-motion elements as plain DOM (jsdom can't run projection).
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
// Legacy single-lane list (no tag columns) keeps the rows flat + easy to query.
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: false, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))

const startNow = vi.hoisted(() => vi.fn())
const held = vi.hoisted(() => ({ actions: new Set<string>() }))
vi.mock('../hooks/sharedCrew/useOwnerOnlyAction', () => ({ useOwnerOnlyAction: (action: string) => held.actions.has(action) }))
vi.mock('../api/client', () => {
  const fns = new Map<string, unknown>()
  return {
    SEARCH_MIN_CHARS: 2,
    api: new Proxy({} as Record<string, unknown>, {
      get: (_t, name: string) => {
        if (name === 'chatSlotStartNow') return startNow
        if (!fns.has(name)) fns.set(name, vi.fn().mockResolvedValue([]))
        return fns.get(name)
      },
    }),
  }
})

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})

import { api } from '../api/client'
import ChatSidebar from '../pages/ChatSidebar'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'

function renderSidebar(slots: ChatSlot[], unread: string[] = [], onSelectSlot?: (key: string) => void, seed?: (qc: QueryClient) => void) {
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: unread, updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: { activeSlot: null, slotStatusDetail: {} } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], [])
  seed?.(qc)
  const view = render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={slots} activeSlot={null} unreadSlots={unread}
              history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]}
              onSelectSlot={onSelectSlot}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return { ...view, store, qc }
}

beforeEach(() => {
  localStorage.clear()
  held.actions.clear()
  setGatewayConnected(true)
  startNow.mockReset().mockResolvedValue({ ok: true })
  vi.mocked(api.sharedCrewCapacity).mockResolvedValue([] as never)
  vi.mocked(api.chatFolders).mockResolvedValue([])
})
afterEach(() => {
  __resetGatewayConnectedForTests()
  vi.clearAllMocks()
})

const queuedRow: ChatSlot = { key: 'k-wait', title: 'waiting', running: true, messages: 3, admission_queued: true, admission_work_id: 'w-row' }

describe('chat sidebar, Start now on a queued row', () => {
  it('offers the owner Start now, naming the turn the row shows', async () => {
    const { getByTestId } = renderSidebar([queuedRow])
    fireEvent.click(getByTestId('start-now'))
    await waitFor(() => expect(startNow).toHaveBeenCalledWith('k-wait', 'w-row'))
  })

  it('says what Start now costs beside the row button', () => {
    const { getByTestId } = renderSidebar([queuedRow])
    const button = getByTestId('start-now')
    expect(document.getElementById(button.getAttribute('aria-describedby') ?? '')).toHaveTextContent('Runs this turn now, ahead of the limit, using one early start. Other queued turns keep their place. Up to two can start early at once.')
  })

  it('shows one list notice for a failed capacity refresh and keeps the warning in each button’s tip', async () => {
    startNow.mockResolvedValue({ ok: false, code: 'not_queued' })
    const second: ChatSlot = { ...queuedRow, key: 'k-wait-2', title: 'also waiting', admission_work_id: 'w-row-2' }
    const selectSlot = vi.fn()
    const { getAllByTestId, findByTestId, queryByTestId, qc, store } = renderSidebar([queuedRow, second], [], selectSlot)
    const buttons = getAllByTestId('start-now')
    expect(buttons).toHaveLength(2)
    await waitFor(() => expect(qc.getQueryState(sharedCrewKeys.capacity)?.status).toBe('success'))
    expect(queryByTestId('sidebar-capacity-error')).toBeNull()
    vi.mocked(api.sharedCrewCapacity).mockRejectedValue(new Error('capacity read failed'))
    fireEvent.click(buttons[0])
    const notice = await findByTestId('sidebar-capacity-error')
    expect(getAllByTestId('sidebar-capacity-error')).toHaveLength(1)
    expect(within(notice).getByText('Could not check how many turns can start early.')).toBeVisible()
    expect(notice).not.toHaveTextContent('Start now may still work.')
    expect(document.body).not.toHaveTextContent('capacity read failed')
    expect(queryByTestId('row-capacity-hint')).toBeNull()
    expect(within(notice).queryByRole('button', { name: 'Try again' })).toBeNull()
    for (const button of buttons) {
      expect(document.getElementById(button.getAttribute('aria-describedby') ?? '')).toHaveTextContent('May be refused: the number of early starts is not known.')
    }
    fireEvent.click(within(notice).getByRole('button', { name: 'Ask the agent' }))
    expect(selectSlot).not.toHaveBeenCalled()
    expect(store.getState().chat.activeSlot).toBeNull()
  })

  it('removes the notice when the only visible queued row has no work ID', async () => {
    vi.mocked(api.sharedCrewCapacity).mockRejectedValue(new Error('capacity read failed'))
    const olderRow = { ...queuedRow, key: 'z', title: 'Zebra', admission_work_id: undefined }
    const { getByPlaceholderText, getByText, findByTestId, queryByTestId } = renderSidebar([queuedRow, olderRow])
    expect(await findByTestId('sidebar-capacity-error')).toBeVisible()
    fireEvent.change(getByPlaceholderText('Search sessions…'), { target: { value: 'z' } })
    await waitFor(() => expect(queryByTestId('start-now')).toBeNull())
    expect(getByText('Zebra')).toBeVisible()
    expect(queryByTestId('sidebar-capacity-error')).toBeNull()
  })

  it('keeps the notice off the list while its only Start now button is inside a collapsed folder', async () => {
    const folder = { id: 'f1', name: 'Waiting turns', order: 0, collapsed: true }
    vi.mocked(api.chatFolders).mockResolvedValue([folder])
    vi.mocked(api.sharedCrewCapacity).mockRejectedValue(new Error('capacity read failed'))
    const { getByTestId, queryByTestId, qc } = renderSidebar([{ ...queuedRow, folder_id: folder.id }], [], undefined,
      client => client.setQueryData(['chat-folders'], [folder]))
    await waitFor(() => {
      expect(getByTestId('start-now').closest('[inert]')).toBeTruthy()
      expect(document.getElementById(getByTestId('start-now').getAttribute('aria-describedby') ?? '')).toHaveTextContent('May be refused')
    })
    expect(qc.getQueryState(sharedCrewKeys.capacity)?.status).toBe('error')
    expect(queryByTestId('sidebar-capacity-error')).toBeNull()
  })

  it('leaves the offline notice to the connection banner', async () => {
    const error = Object.assign(new Error('host offline'), { status: 503, body: '{"reason":"crew_not_connected"}' })
    vi.mocked(api.sharedCrewCapacity).mockRejectedValue(error)
    const { getByTestId, queryByTestId } = renderSidebar([queuedRow])
    const button = getByTestId('start-now')
    await waitFor(() => expect(document.getElementById(button.getAttribute('aria-describedby') ?? '')).toHaveTextContent('May be refused'))
    expect(queryByTestId('sidebar-capacity-error')).toBeNull()
  })

  it('shows a teammate no count-unknown warning when the shared capacity read has failed', () => {
    held.actions.add('start_now.use')
    const { getByText, queryByTestId } = renderSidebar([queuedRow], [], undefined, qc => {
      qc.getQueryCache().build(qc, { queryKey: sharedCrewKeys.capacity }).setState({ status: 'error', error: new Error('capacity read failed'), fetchStatus: 'idle' })
    })
    expect(getByText('Queued')).toBeTruthy()
    expect(queryByTestId('start-now')).toBeNull()
    expect(queryByTestId('sidebar-capacity-error')).toBeNull()
    expect(document.body).not.toHaveTextContent('Could not check how many turns can start early.')
    expect(document.body).not.toHaveTextContent('May be refused')
  })

  it('offers a teammate nothing on the row the owner gets it on', () => {
    const owner = renderSidebar([queuedRow])
    expect(owner.getByTestId('start-now')).toBeTruthy()
    owner.unmount()
    held.actions.add('start_now.use')
    const { getByText, queryByTestId } = renderSidebar([queuedRow])
    expect(getByText('Queued')).toBeTruthy()
    expect(queryByTestId('start-now')).toBeNull()
  })

  it('keeps refusal feedback outside the truncating status line', async () => {
    startNow.mockResolvedValue({ ok: false, code: 'start_now_limit' })
    const { getByTestId, findByTestId } = renderSidebar([queuedRow])
    const button = getByTestId('start-now')
    fireEvent.click(button)
    const feedback = await findByTestId('start-now-feedback')
    const statusLine = button.closest('.truncate')
    expect(statusLine).toBeTruthy()
    expect(statusLine?.contains(feedback)).toBe(false)
    expect(feedback).toHaveTextContent('Two messages already started early')
  })

  const refuse = async () => {
    startNow.mockResolvedValue({ ok: false, code: 'start_now_limit' })
    const view = renderSidebar([queuedRow])
    const button = view.getByTestId('start-now')
    button.focus()
    fireEvent.click(button)
    await view.findByTestId('start-now-feedback')
    return { ...view, button }
  }

  it('closes the refusal on Escape and gives focus back to Start now', async () => {
    const { button, queryByTestId } = await refuse()
    ;(document.activeElement as HTMLElement | null)?.blur()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(queryByTestId('start-now-feedback')).toBeNull())
    expect(document.activeElement).toBe(button)
  })

  it('closes the refusal on a press outside it', async () => {
    const { queryByTestId } = await refuse()
    // Radix arms its outside-press listener one task after the popover opens.
    await new Promise(resolve => setTimeout(resolve, 0))
    fireEvent.pointerDown(document.body)
    fireEvent.click(document.body)
    await waitFor(() => expect(queryByTestId('start-now-feedback')).toBeNull())
  })

  it('closes the refusal from its close control without selecting the row', async () => {
    const { button, getByTestId, queryByTestId, store } = await refuse()
    fireEvent.click(within(getByTestId('start-now-feedback')).getByRole('button', { name: 'Dismiss' }))
    await waitFor(() => expect(queryByTestId('start-now-feedback')).toBeNull())
    expect(document.activeElement).toBe(button)
    expect(store.getState().chat.activeSlot).toBeNull()
  })

  it('closes the refusal when the list scrolls', async () => {
    const { queryByTestId } = await refuse()
    fireEvent.scroll(document.body)
    await waitFor(() => expect(queryByTestId('start-now-feedback')).toBeNull())
  })

  it('does not select the row when Start now is clicked again while pending', async () => {
    let resolveStart: (value: { ok: true }) => void = () => {}
    const selectSlot = vi.fn()
    startNow.mockImplementation(() => new Promise(resolve => { resolveStart = resolve }))
    const { getByTestId, store } = renderSidebar([queuedRow], [], selectSlot)
    const button = getByTestId('start-now')
    fireEvent.click(button)
    await waitFor(() => expect(button).toHaveAttribute('aria-busy', 'true'))
    fireEvent.mouseDown(button)
    fireEvent.mouseUp(button)
    fireEvent.click(button)
    expect(selectSlot).not.toHaveBeenCalled()
    expect(store.getState().chat.activeSlot).toBeNull()
    resolveStart({ ok: true })
    await waitFor(() => expect(button).not.toHaveAttribute('aria-busy'))
  })

  it('does not select the row when the refusal hand-off is clicked', async () => {
    startNow.mockRejectedValue(new Error('start failed at runtime'))
    const { getByTestId, findByTestId, store } = renderSidebar([queuedRow])
    fireEvent.click(getByTestId('start-now'))
    const notice = await findByTestId('start-now-error')
    fireEvent.click(within(notice).getByRole('button', { name: 'Ask the agent' }))
    expect(store.getState().chat.activeSlot).toBeNull()
  })

  it('keeps Ask the agent beside the sentence in the wide popover', async () => {
    startNow.mockRejectedValue(new Error('start failed at runtime'))
    const { getByTestId, findByTestId } = renderSidebar([queuedRow])
    fireEvent.click(getByTestId('start-now'))
    expect(await findByTestId('start-now-error')).not.toHaveClass('flex-wrap')
  })
})
