/**
 * Regression tests for the session menu's popout items rendered INSIDE a
 * popout window (review). The header menu re-renders inside the
 * popout (`ChatPage embedMode="chat"` includes `ChatHeaderMenu`), but a popout
 * never holds its OWN slot in the coordination map (BroadcastChannel doesn't
 * self-deliver), so keying purely off `isPoppedOut` would wrongly offer
 * "Pop out to window" for the session that is already this window — and
 * clicking it would `window.open` into the popout's own window name, reloading
 * it in place. The menu must key off `isSelfPopout` and offer only
 * "Bring back to main" there.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'

vi.mock('../api/client', () => ({
  api: {
    slackChannels: vi.fn().mockResolvedValue([]),
    mcpActive: vi.fn().mockResolvedValue([]),
    setSlotColor: vi.fn().mockResolvedValue({}),
    chatFolders: vi.fn().mockResolvedValue([]),
  },
}))

import { ChatHeaderMenu } from '../pages/chat/ChatHeaderMenu'
import { registerPopout, __resetForTests, __setNavigateForTests } from '../utils/chatPopout'
import { FilePopoutHost } from '../components/FilePopoutHost'
import { useFilePopout } from '../components/filePopoutContext'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'

const dashboardState = {
  status: {}, connected: true, slots: [], approvalMode: 'normal',
  channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
  subagentRunning: {}, subagentDetails: {}, subagentText: {},
  sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
} as unknown as RootState['dashboard']

const slot = { key: 'chat-1', title: 'My Session' } as unknown as ChatSlot

function renderMenu(props: { omitPopout?: boolean; onSplitDown?: () => void } = {}) {
  const store = createTestStore({ dashboard: { ...dashboardState, slots: [{ ...slot }] } })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const utils = render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatHeaderMenu activeSlot={slot.key} {...props} />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  // Radix DropdownMenuTrigger opens on keyboard activation — the path jsdom
  // handles, unlike the PointerEvent-driven mouse open.
  fireEvent.keyDown(utils.container.querySelector('button')!, { key: 'Enter' })
  return utils
}

beforeEach(() => {
  __resetForTests()
  vi.clearAllMocks()
})

afterEach(() => {
  __resetForTests()
  vi.restoreAllMocks()
})

describe('SessionActionsMenu popout items', () => {
  it('main window: offers "Pop out to window" for a not-popped-out session', async () => {
    renderMenu()
    expect(await screen.findByText('Pop out to window')).toBeTruthy()
    expect(screen.queryByText('Bring back to main')).toBeNull()
  })

  it('inside the popout window: offers only "Bring back to main" for its own session', async () => {
    registerPopout(slot.key) // this window IS the popout for chat-1
    renderMenu()
    expect(await screen.findByText('Bring back to main')).toBeTruthy()
    expect(screen.queryByText('Pop out to window')).toBeNull()
    expect(screen.queryByText('Focus popped-out window')).toBeNull()
  })

  it('inside the popout: "Bring back to main" runs the deep-link-safe return path', async () => {
    registerPopout(slot.key)
    vi.spyOn(window, 'close').mockImplementation(() => {}) // jsdom window stays open → fallback navigates
    const navigated: string[] = []
    __setNavigateForTests(url => navigated.push(url))
    renderMenu()
    fireEvent.click(await screen.findByText('Bring back to main'))
    expect(navigated).toEqual(['/chat?sid=chat-1'])
  })

  // The phone chat page's single bar has a trailing ⋯ menu that owns "Pop out
  // to window" / "Focus popped-out window"; the title menu next to it leaves
  // them out so one action is not offered twice. The rest of the menu is
  // untouched, and "Bring back to main" (no other home) is not part of the
  // omission -- the self-popout case above keeps pinning it.
  it('omitPopout: leaves out pop out / focus and keeps the rest of the menu', async () => {
    renderMenu({ omitPopout: true })
    expect(await screen.findByTestId('session-menu-copy')).toBeTruthy()
    expect(screen.queryByText('Pop out to window')).toBeNull()
    expect(screen.queryByText('Focus popped-out window')).toBeNull()
  })
})

// The shell denies every window.open from an app's desktop window, so the row did nothing there.
describe("in an app's desktop window", () => {
  afterEach(() => window.history.replaceState(null, '', '/'))

  it('offers no pop out in the session menu, and keeps the rest', async () => {
    window.history.replaceState(null, '', '/popout/desktop/pets/panel')
    renderMenu()
    expect(await screen.findByTestId('session-menu-copy')).toBeTruthy()
    expect(screen.queryByText('Pop out to window')).toBeNull()
  })

  it("offers a file link no pop out", () => {
    const Probe = () => <i data-testid="probe" data-offered={String(useFilePopout('/a.md') !== null)} />
    const host = () => render(<FilePopoutHost slot="chat-1"><Probe /></FilePopoutHost>)
    const main = host()
    expect(screen.getByTestId('probe').dataset.offered).toBe('true')
    main.unmount()
    window.history.replaceState(null, '', '/popout/desktop/pets/panel')
    host()
    expect(screen.getByTestId('probe').dataset.offered).toBe('false')
  })
})

// The desktop header menu's Split down row (#18880). It is a window-layout
// action like pop-out, so it sits right after the pop-out rows; nothing above
// it may move, because Rename and Pin are reached by habit. There is no Split
// right row: the split view button beside the title already starts that one.
describe('ChatHeaderMenu split down row', () => {
  const labels = () => screen.getAllByRole('menuitem').map(el => el.textContent?.trim())

  it('puts Split down right after Pop out to window, with no Split right row', async () => {
    renderMenu({ onSplitDown: vi.fn() })
    await screen.findByText('Split down')

    const rows = labels()
    const at = rows.indexOf('Pop out to window')
    expect(at).toBeGreaterThan(-1)
    // The Copy submenu row opens the next group.
    expect(rows.slice(at, at + 3)).toEqual(['Pop out to window', 'Split down', 'Copy'])
    expect(rows.indexOf('Pin')).toBeLessThan(at)
    expect(rows).not.toContain('Split right')
  })

  it('keeps every row above Split down where it was, Rename and Pin included', async () => {
    const first = renderMenu({ onSplitDown: vi.fn() })
    await screen.findByText('Split down')
    const withSplit = labels()
    first.unmount()

    renderMenu()
    await screen.findByTestId('session-menu-copy')
    const without = labels()

    const upTo = withSplit.indexOf('Pop out to window') + 1
    expect(without.slice(0, upTo)).toEqual(withSplit.slice(0, upTo))
    expect(without).toEqual(withSplit.filter(l => l !== 'Split down'))
  })

  it('calls onSplitDown when Split down is chosen', async () => {
    const onSplitDown = vi.fn()
    renderMenu({ onSplitDown })
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Split down' }))

    expect(onSplitDown).toHaveBeenCalledTimes(1)
  })
})
