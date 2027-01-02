/**
 * Coverage-focused tests for EmbedTabStrip — the tab bar the Kiro Crew IDE
 * plugin renders above the embedded chat.
 *
 * EmbedComponents.test.tsx already exercises the render + click paths, so this
 * file aims at the cold half of the component:
 *   - loadTabs() fallbacks (window injection, malformed storage, no active slot)
 *   - the shift+click "create a chat directly" mutation and its onSuccess
 *   - the plugin-pushed `kirocrew-tab-state` event landing on a Sessions tab
 *   - the activeSlot-sync effect (all four of its outcomes)
 *   - the slot-deletion effect collapsing back to a Sessions tab
 *   - keyboard activation, wheel scrolling, and the pointer drag-reorder
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore, expectWheelToScrollRow } from './helpers'
import type { RootState } from '../store'

const mockNavigate = vi.fn()
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom')
  return { ...actual, useNavigate: () => mockNavigate }
})

vi.mock('../store/chatSlice', async () => {
  const actual = await vi.importActual('../store/chatSlice')
  return { ...actual, createSlot: vi.fn(() => ({ unwrap: () => Promise.resolve({ key: 'new-slot' }) })) }
})

import EmbedTabStrip from '../components/EmbedTabStrip'
import { createSlot, setActiveSlot } from '../store/chatSlice'
import { removeSlotOptimistic, sseSlots, sseSlotsPartial, sseSlotsRestoring } from '../store/dashboardSlice'

const STORAGE_KEY = 'kirocrew-embed-tabs'
const STORAGE_INDEX_KEY = 'kirocrew-embed-active-index'

/** Tab state the host plugin injects onto `window`. */
interface EmbedTabsWindow extends Window {
  __kirocrewTabs?: string[]
  __kirocrewActiveTabIndex?: number
}
const tabsWindow = window as EmbedTabsWindow

type Slots = RootState['dashboard']['slots']

const DEFAULT_SLOTS = [
  { key: 'chat-1', title: 'First Chat' },
  { key: 'chat-2', title: 'Second Chat' },
  { key: 'chat-3', title: 'Third Chat' },
] as unknown as Slots

let queryClient: QueryClient

/**
 * Redux Toolkit REPLACES a preloaded slice rather than merging it with
 * initialState, so spread the real defaults before applying overrides —
 * otherwise reducers see a slice with missing keys.
 */
function makeStore(opts: { slots?: Slots; activeSlot?: string | null; unread?: string[] } = {}) {
  const defaults = createTestStore().getState()
  return createTestStore({
    dashboard: {
      ...defaults.dashboard,
      // The socket is open and has sent its list, so a session it leaves out is gone.
      connected: true,
      slots: opts.slots ?? DEFAULT_SLOTS,
      unreadSlots: opts.unread ?? [],
    },
    chat: { ...defaults.chat, activeSlot: opts.activeSlot === undefined ? 'chat-1' : opts.activeSlot },
  })
}

function wrap(store: ReturnType<typeof makeStore>, path = '/embed/sessions') {
  const utils = render(
    <Provider store={store}>
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={[path]}>
          <EmbedTabStrip />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>
  )
  return { ...utils, store }
}

function seed(tabs: string[], index = 0) {
  sessionStorage.setItem(STORAGE_KEY, JSON.stringify(tabs))
  sessionStorage.setItem(STORAGE_INDEX_KEY, String(index))
}

function storedTabs(): string[] {
  return JSON.parse(sessionStorage.getItem(STORAGE_KEY) ?? '[]') as string[]
}

function tabTitles(): string[] {
  return screen.getAllByRole('tab').map(el => el.textContent ?? '')
}

function makeRect(left: number, right: number): DOMRect {
  return {
    left, right, top: 0, bottom: 24, width: right - left, height: 24,
    x: left, y: 0, toJSON: () => ({}),
  } as DOMRect
}

/** The scroll container is the tabs' shared parent. */
function stripOf(tabs: HTMLElement[]): HTMLElement {
  return tabs[0].parentElement as HTMLElement
}

/**
 * happy-dom reports every rect as zero and treats scrollLeft as read-only, so
 * lay the tabs out at 100px each (mid-points 50 / 150 / 250) inside a 0..400
 * strip and give the strip a writable scroll offset. Without this the drop
 * target arithmetic and the edge auto-scroll cannot be observed at all.
 */
function layOut(tabs: HTMLElement[]) {
  const strip = stripOf(tabs)
  strip.getBoundingClientRect = () => makeRect(0, 400)
  tabs.forEach((el, i) => { el.getBoundingClientRect = () => makeRect(i * 100, i * 100 + 100) })
  Object.defineProperty(strip, 'scrollLeft', { value: 0, writable: true, configurable: true })
  return strip
}

/** Let the component's `setTimeout(..., 0)` persist callback run. */
async function flushTimers() {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
}

beforeEach(() => {
  vi.clearAllMocks()
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  sessionStorage.clear()
  delete tabsWindow.__kirocrewTabs
  delete tabsWindow.__kirocrewActiveTabIndex
})

afterEach(() => {
  sessionStorage.clear()
  delete tabsWindow.__kirocrewTabs
  delete tabsWindow.__kirocrewActiveTabIndex
})

describe('EmbedTabStrip — initial tab resolution', () => {
  it('adopts tabs injected on window by the host plugin', () => {
    tabsWindow.__kirocrewTabs = ['chat-2', 'chat-3']
    tabsWindow.__kirocrewActiveTabIndex = 1
    wrap(makeStore({ activeSlot: null }))
    expect(tabTitles()).toEqual(['Second Chat', 'Third Chat'])
    expect(mockNavigate).toHaveBeenCalledWith('/embed/chat/chat-3?sid=chat-3', { replace: true })
  })

  it('labels an untitled tab "Untitled session" and keeps its key only in the hover (#23084)', () => {
    // The stored title of an untitled session can equal its key.
    tabsWindow.__kirocrewTabs = ['chat-u', 'chat-2']
    tabsWindow.__kirocrewActiveTabIndex = 0
    wrap(makeStore({
      activeSlot: null,
      slots: [{ key: 'chat-u', title: 'chat-u' }, { key: 'chat-2', title: 'Second Chat' }] as unknown as Slots,
    }))
    expect(tabTitles()).toEqual(['Untitled session', 'Second Chat'])
    const [untitled, titled] = screen.getAllByRole('tab')
    expect(untitled.getAttribute('title')).toBe('Untitled session · chat-u')
    expect(titled.getAttribute('title')).toBe('Second Chat')
  })

  it('shows the slug of a tab with no slot row, not "Untitled session" (#23084)', () => {
    // A missing row means the title is unknown, not that the session has none.
    // Before the slot list hydrates every restored tab is in that state.
    tabsWindow.__kirocrewTabs = ['chat-gone']
    tabsWindow.__kirocrewActiveTabIndex = 0
    wrap(makeStore({ activeSlot: null, slots: [] as unknown as Slots }))
    expect(tabTitles()).toEqual(['chat-gone'])
    expect(screen.getByRole('tab').getAttribute('title')).toBe('chat-gone')
  })

  it('ignores malformed stored state and falls back to the active slot', () => {
    sessionStorage.setItem(STORAGE_KEY, 'not-json')
    wrap(makeStore({ activeSlot: 'chat-2' }))
    expect(tabTitles()).toEqual(['Second Chat'])
  })

  it('ignores an empty stored tab list and falls back to the active slot', () => {
    seed([], 0)
    wrap(makeStore({ activeSlot: 'chat-2' }))
    expect(tabTitles()).toEqual(['Second Chat'])
  })

  it('skips the mount navigation when the stored index points past the last tab', () => {
    seed(['chat-1'], 5)
    wrap(makeStore())
    expect(mockNavigate).not.toHaveBeenCalled()
  })
})

function selectedTabs(): boolean[] {
  return screen.getAllByRole('tab').map(el => el.getAttribute('aria-selected') === 'true')
}

describe('EmbedTabStrip — opened on a chat link', () => {
  it('stays on the linked chat in a fresh window with nothing to restore', () => {
    wrap(makeStore({ activeSlot: null }), '/embed/chat/chat-2?sid=chat-2')
    expect(tabTitles()).toEqual(['Second Chat'])
    expect(mockNavigate).toHaveBeenCalledWith('/embed/chat/chat-2?sid=chat-2', { replace: true })
    expect(mockNavigate).not.toHaveBeenCalledWith('/embed/sessions', expect.anything())
    expect(storedTabs()).toEqual(['chat-2'])
  })

  it('selects the linked chat when a restored tab already holds it', () => {
    seed(['chat-1', 'chat-2'], 0)
    wrap(makeStore(), '/embed/chat/chat-2')
    expect(tabTitles()).toEqual(['First Chat', 'Second Chat'])
    expect(selectedTabs()).toEqual([false, true])
    expect(mockNavigate).toHaveBeenCalledWith('/embed/chat/chat-2?sid=chat-2', { replace: true })
  })

  it('turns a restored Sessions tab into the linked chat', () => {
    seed(['chat-1', ''], 1)
    wrap(makeStore(), '/embed/chat/chat-3')
    expect(tabTitles()).toEqual(['First Chat', 'Third Chat'])
    expect(selectedTabs()).toEqual([false, true])
    expect(storedTabs()).toEqual(['chat-1', 'chat-3'])
  })

  it('adds the linked chat as a new active tab when no restored tab can take it', () => {
    tabsWindow.__kirocrewTabs = ['chat-1']
    wrap(makeStore(), '/embed/chat/chat-3')
    expect(tabTitles()).toEqual(['First Chat', 'Third Chat'])
    expect(selectedTabs()).toEqual([false, true])
    expect(mockNavigate).toHaveBeenCalledWith('/embed/chat/chat-3?sid=chat-3', { replace: true })
    expect(storedTabs()).toEqual(['chat-1', 'chat-3'])
  })

  it('keeps host-injected tabs in order when the link names one of them', () => {
    tabsWindow.__kirocrewTabs = ['chat-1', 'chat-3']
    tabsWindow.__kirocrewActiveTabIndex = 0
    wrap(makeStore(), '/embed/chat/chat-3')
    expect(tabTitles()).toEqual(['First Chat', 'Third Chat'])
    expect(selectedTabs()).toEqual([false, true])
  })

  it('still opens the linked chat and tells the host when storage refuses writes', () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('quota', 'QuotaExceededError')
    })
    const events: unknown[] = []
    const onUpdate = (e: Event) => events.push((e as CustomEvent).detail)
    window.addEventListener('kirocrew-tab-update', onUpdate)
    try {
      wrap(makeStore({ activeSlot: null }), '/embed/chat/chat-2')
      expect(tabTitles()).toEqual(['Second Chat'])
      expect(mockNavigate).toHaveBeenCalledWith('/embed/chat/chat-2?sid=chat-2', { replace: true })
      expect(events).toEqual([{ tabs: ['chat-2'], activeIndex: 0 }])
    } finally {
      window.removeEventListener('kirocrew-tab-update', onUpdate)
      setItem.mockRestore()
    }
  })

  it('treats /embed/chat/ with no slug as no link and restores the tabs', () => {
    seed(['chat-1'], 0)
    wrap(makeStore(), '/embed/chat/')
    expect(tabTitles()).toEqual(['First Chat'])
    expect(mockNavigate).toHaveBeenCalledWith('/embed/chat/chat-1?sid=chat-1', { replace: true })
  })
})

describe('EmbedTabStrip — shift+click creates a chat directly', () => {
  it('adds no tab when the created slot comes back without a key', async () => {
    vi.mocked(createSlot).mockReturnValueOnce(
      { unwrap: () => Promise.resolve({}) } as unknown as ReturnType<typeof createSlot>
    )
    seed(['chat-1'], 0)
    wrap(makeStore())
    fireEvent.click(screen.getByLabelText('New tab'), { shiftKey: true })
    await waitFor(() => expect(vi.mocked(createSlot)).toHaveBeenCalled())
    await flushTimers()
    expect(tabTitles()).toEqual(['First Chat'])
    expect(storedTabs()).toEqual(['chat-1'])
  })
})

describe('EmbedTabStrip — plugin-pushed tab state', () => {
  it('navigates to the sessions list when the pushed active tab is empty', () => {
    seed(['chat-1'], 0)
    wrap(makeStore())
    mockNavigate.mockClear()
    act(() => {
      window.dispatchEvent(new CustomEvent('kirocrew-tab-state', { detail: { tabs: ['', 'chat-2'], activeIndex: 0 } }))
    })
    expect(mockNavigate).toHaveBeenCalledWith('/embed/sessions')
    expect(tabTitles()).toEqual(['Sessions', 'Second Chat'])
    expect(storedTabs()).toEqual(['', 'chat-2'])
  })

  it('defaults the pushed active index to the first tab when it is not a number', () => {
    seed(['chat-1'], 0)
    wrap(makeStore())
    act(() => {
      window.dispatchEvent(new CustomEvent('kirocrew-tab-state', { detail: { tabs: ['chat-3', 'chat-2'] } }))
    })
    expect(sessionStorage.getItem(STORAGE_INDEX_KEY)).toBe('0')
    expect(mockNavigate).toHaveBeenCalledWith('/embed/chat/chat-3?sid=chat-3')
  })

  it('ignores a pushed payload whose tabs field is not an array', () => {
    seed(['chat-1'], 0)
    wrap(makeStore())
    act(() => {
      window.dispatchEvent(new CustomEvent('kirocrew-tab-state', { detail: { tabs: 'chat-2' } }))
    })
    expect(tabTitles()).toEqual(['First Chat'])
  })
})

describe('EmbedTabStrip — syncing with the active slot', () => {
  it('drops the Sessions tab when the chosen slot is already open elsewhere', () => {
    seed(['', 'chat-2'], 0)
    const { store } = wrap(makeStore())
    act(() => { store.dispatch(setActiveSlot('chat-2')) })
    expect(screen.queryByText('Sessions')).toBeNull()
    expect(tabTitles()).toEqual(['Second Chat'])
    expect(storedTabs()).toEqual(['chat-2'])
    expect(sessionStorage.getItem(STORAGE_INDEX_KEY)).toBe('0')
  })

  it('replaces the Sessions tab in place when a brand-new slot becomes active', () => {
    seed([''], 0)
    const { store } = wrap(makeStore())
    act(() => { store.dispatch(setActiveSlot('chat-3')) })
    expect(tabTitles()).toEqual(['Third Chat'])
    expect(mockNavigate).toHaveBeenCalledWith('/embed/chat/chat-3?sid=chat-3')
    expect(storedTabs()).toEqual(['chat-3'])
  })

  it('does nothing when the active slot already matches the active tab', () => {
    seed(['chat-1', 'chat-2'], 1)
    const { store } = wrap(makeStore())
    mockNavigate.mockClear()
    act(() => { store.dispatch(setActiveSlot('chat-2')) })
    expect(sessionStorage.getItem(STORAGE_INDEX_KEY)).toBe('1')
    expect(mockNavigate).not.toHaveBeenCalled()
  })

  it('does nothing when the active index has no tab behind it', () => {
    seed(['chat-1'], 4)
    const { store } = wrap(makeStore())
    act(() => { store.dispatch(setActiveSlot('chat-2')) })
    expect(tabTitles()).toEqual(['First Chat'])
    expect(mockNavigate).not.toHaveBeenCalled()
  })
})

describe('EmbedTabStrip — deleted slots', () => {
  it('collapses to a Sessions tab and navigates there when every chat tab is gone', () => {
    seed(['', 'chat-9'], 1)
    wrap(makeStore())
    expect(tabTitles()).toEqual(['Sessions'])
    expect(mockNavigate).toHaveBeenCalledWith('/embed/sessions')
    expect(storedTabs()).toEqual([''])
  })

  it('leaves an inactive tab list untouched when the deleted tab was not active', () => {
    seed(['chat-1', 'chat-9'], 0)
    wrap(makeStore())
    mockNavigate.mockClear()
    expect(tabTitles()).toEqual(['First Chat'])
    expect(mockNavigate).not.toHaveBeenCalledWith('/embed/sessions')
  })

  it('drops a closed tab also when the list was empty for a moment while sessions are restored', () => {
    seed(['chat-9', 'chat-1', 'chat-2'], 2)
    const store = makeStore({ slots: DEFAULT_SLOTS.filter(s => s.key === 'chat-1') })
    act(() => { store.dispatch(sseSlotsPartial(true)); store.dispatch(sseSlotsRestoring([1, 4])) })
    wrap(store)
    act(() => { store.dispatch(removeSlotOptimistic('chat-1')) })
    expect(storedTabs()).toEqual(['chat-9', 'chat-1', 'chat-2'])
    act(() => { store.dispatch(sseSlots([{ key: 'chat-2', title: 'Two', messages: 1, running: false }])) })
    expect(storedTabs()).toEqual(['chat-9', 'chat-2'])
  })

  it('keeps tabs whose sessions are still being restored, and drops one closed meanwhile', () => {
    seed(['chat-9', 'chat-1', 'chat-2'], 0)
    const store = makeStore()
    act(() => { store.dispatch(sseSlotsPartial(true)); store.dispatch(sseSlotsRestoring([3, 4])) })
    wrap(store)
    expect(storedTabs()).toEqual(['chat-9', 'chat-1', 'chat-2'])
    expect(mockNavigate).not.toHaveBeenCalledWith('/embed/chat/chat-1?sid=chat-1')
    act(() => { store.dispatch(removeSlotOptimistic('chat-2')) })
    expect(storedTabs()).toEqual(['chat-9', 'chat-1'])
    // The list is complete and still leaves it out: the session is gone.
    act(() => { store.dispatch(sseSlotsPartial(false)); store.dispatch(sseSlotsRestoring(null)) })
    expect(storedTabs()).toEqual(['chat-1'])
  })
})

describe('EmbedTabStrip — selection and scrolling', () => {
  it('navigates to the sessions list when the Sessions tab is clicked', () => {
    seed(['chat-1', ''], 0)
    wrap(makeStore())
    mockNavigate.mockClear()
    fireEvent.click(screen.getByText('Sessions'))
    expect(mockNavigate).toHaveBeenCalledWith('/embed/sessions')
    expect(sessionStorage.getItem(STORAGE_INDEX_KEY)).toBe('1')
  })

  it('activates a tab on Enter and on Space', () => {
    seed(['chat-1', 'chat-2'], 0)
    wrap(makeStore())
    const tabs = screen.getAllByRole('tab')
    fireEvent.keyDown(tabs[1], { key: 'Enter' })
    expect(mockNavigate).toHaveBeenCalledWith('/embed/chat/chat-2?sid=chat-2')
    mockNavigate.mockClear()
    fireEvent.keyDown(screen.getAllByRole('tab')[0], { key: ' ' })
    expect(mockNavigate).toHaveBeenCalledWith('/embed/chat/chat-1?sid=chat-1')
  })

  it('navigates back to the current tab when it is picked from the all-tabs menu', () => {
    seed(['chat-1', 'chat-2'], 0)
    wrap(makeStore())
    mockNavigate.mockClear()
    // Opened from the keyboard: a pointer press does not open the menu in this file.
    act(() => { fireEvent.keyDown(screen.getByTestId('all-tabs-trigger'), { key: 'Enter' }) })
    act(() => { fireEvent.click(screen.getAllByRole('menuitemradio')[0]) })
    expect(mockNavigate).toHaveBeenCalledWith('/embed/chat/chat-1?sid=chat-1')
  })

  it('ignores other keys', () => {
    seed(['chat-1', 'chat-2'], 0)
    wrap(makeStore())
    mockNavigate.mockClear()
    fireEvent.keyDown(screen.getAllByRole('tab')[1], { key: 'a' })
    expect(mockNavigate).not.toHaveBeenCalled()
  })

  it('turns vertical wheel movement into horizontal scrolling', () => {
    seed(['chat-1', 'chat-2'], 0)
    wrap(makeStore())
    expectWheelToScrollRow(stripOf(screen.getAllByRole('tab')))
  })
})

describe('EmbedTabStrip — pointer drag reorder', () => {
  it('activates the tab the drag starts on', () => {
    seed(['chat-1', 'chat-2'], 0)
    wrap(makeStore())
    const tabs = screen.getAllByRole('tab')
    layOut(tabs)
    mockNavigate.mockClear()
    fireEvent.pointerDown(tabs[1], { clientX: 150, pointerId: 1 })
    expect(mockNavigate).toHaveBeenCalledWith('/embed/chat/chat-2?sid=chat-2')
    expect(sessionStorage.getItem(STORAGE_INDEX_KEY)).toBe('1')
  })

  it('activates the Sessions tab the drag starts on', () => {
    seed(['chat-1', ''], 0)
    wrap(makeStore())
    const tabs = screen.getAllByRole('tab')
    layOut(tabs)
    mockNavigate.mockClear()
    fireEvent.pointerDown(tabs[1], { clientX: 150, pointerId: 1 })
    expect(mockNavigate).toHaveBeenCalledWith('/embed/sessions')
  })

  it('does not lift the tab until the pointer travels past the threshold', () => {
    seed(['chat-1', 'chat-2'], 0)
    wrap(makeStore())
    const tabs = screen.getAllByRole('tab')
    const strip = layOut(tabs)
    fireEvent.pointerDown(tabs[0], { clientX: 50, pointerId: 1 })
    fireEvent.pointerMove(strip, { clientX: 54 })
    expect(screen.getAllByRole('tab')[0].style.transform).toBe('')
  })

  it('lifts the tab under the cursor once the drag threshold is crossed', () => {
    seed(['chat-1', 'chat-2'], 0)
    wrap(makeStore())
    const tabs = screen.getAllByRole('tab')
    const strip = layOut(tabs)
    fireEvent.pointerDown(tabs[0], { clientX: 50, pointerId: 1 })
    fireEvent.pointerMove(strip, { clientX: 120 })
    const after = screen.getAllByRole('tab')
    expect(after[0].style.transform).toBe('translateX(70px)')
    expect(after[0].style.cursor).toBe('grabbing')
    // Non-dragged tabs animate into their new slot instead of being offset.
    expect(after[1].style.transform).toBe('')
    expect(after[1].style.transition).toBe('transform 200ms ease')
  })

  it('keeps the lifted tab under the cursor when activating it scrolled the strip', () => {
    seed(['chat-1', 'chat-2', 'chat-3'], 0)
    wrap(makeStore())
    const tabs = screen.getAllByRole('tab')
    const strip = layOut(tabs)
    fireEvent.pointerDown(tabs[2], { clientX: 250, pointerId: 1 })
    // The reveal of the newly active tab moves the row under the pointer.
    strip.scrollLeft = 60
    fireEvent.pointerMove(strip, { clientX: 260 })
    expect(screen.getAllByRole('tab')[2].style.transform).toBe('translateX(70px)')
  })

  it('does not start a drag when only the strip scrolled under a press', () => {
    seed(['chat-1', 'chat-2', 'chat-3'], 0)
    wrap(makeStore())
    const tabs = screen.getAllByRole('tab')
    const strip = layOut(tabs)
    fireEvent.pointerDown(tabs[2], { clientX: 250, pointerId: 1 })
    strip.scrollLeft = 60
    fireEvent.pointerMove(strip, { clientX: 251 })
    expect(screen.getAllByRole('tab')[2].style.transform).toBe('')
    fireEvent.pointerUp(strip, { clientX: 20 })
    expect(tabTitles()).toEqual(['First Chat', 'Second Chat', 'Third Chat'])
  })

  it('scrolls the strip when the drag reaches either edge', () => {
    seed(['chat-1', 'chat-2', 'chat-3'], 1)
    wrap(makeStore())
    const tabs = screen.getAllByRole('tab')
    const strip = layOut(tabs)
    fireEvent.pointerDown(tabs[1], { clientX: 150, pointerId: 1 })
    fireEvent.pointerMove(strip, { clientX: 380 })
    expect(strip.scrollLeft).toBe(8)
    fireEvent.pointerMove(strip, { clientX: 10 })
    expect(strip.scrollLeft).toBe(0)
    // Middle of the strip is outside both edge zones.
    fireEvent.pointerMove(strip, { clientX: 200 })
    expect(strip.scrollLeft).toBe(0)
  })

  it('ignores pointer movement when no drag is in flight', () => {
    seed(['chat-1', 'chat-2'], 0)
    wrap(makeStore())
    const strip = layOut(screen.getAllByRole('tab'))
    fireEvent.pointerMove(strip, { clientX: 300 })
    expect(screen.getAllByRole('tab')[0].style.transform).toBe('')
  })

  it('moves a tab to the left when dropped before an earlier tab', async () => {
    seed(['chat-1', 'chat-2', 'chat-3'], 2)
    wrap(makeStore())
    const tabs = screen.getAllByRole('tab')
    const strip = layOut(tabs)
    fireEvent.pointerDown(tabs[2], { clientX: 250, pointerId: 1 })
    fireEvent.pointerMove(strip, { clientX: 100 })
    fireEvent.pointerUp(strip, { clientX: 20 })
    expect(tabTitles()).toEqual(['Third Chat', 'First Chat', 'Second Chat'])
    await flushTimers()
    expect(storedTabs()).toEqual(['chat-3', 'chat-1', 'chat-2'])
    expect(sessionStorage.getItem(STORAGE_INDEX_KEY)).toBe('0')
  })

  it('keeps the order when the drop lands back on the original slot', async () => {
    seed(['chat-1', 'chat-2', 'chat-3'], 0)
    wrap(makeStore())
    const tabs = screen.getAllByRole('tab')
    const strip = layOut(tabs)
    fireEvent.pointerDown(tabs[0], { clientX: 50, pointerId: 1 })
    fireEvent.pointerMove(strip, { clientX: 80 })
    fireEvent.pointerUp(strip, { clientX: 80 })
    expect(tabTitles()).toEqual(['First Chat', 'Second Chat', 'Third Chat'])
    await flushTimers()
    expect(storedTabs()).toEqual(['chat-1', 'chat-2', 'chat-3'])
  })

  it('treats a press without movement as a plain click, not a reorder', async () => {
    seed(['chat-1', 'chat-2'], 0)
    wrap(makeStore())
    const tabs = screen.getAllByRole('tab')
    const strip = layOut(tabs)
    fireEvent.pointerDown(tabs[0], { clientX: 50, pointerId: 1 })
    fireEvent.pointerUp(strip, { clientX: 52 })
    expect(tabTitles()).toEqual(['First Chat', 'Second Chat'])
    await flushTimers()
    expect(storedTabs()).toEqual(['chat-1', 'chat-2'])
  })

  it('clears the lifted state when the drag is cancelled mid-flight', () => {
    seed(['chat-1', 'chat-2'], 0)
    wrap(makeStore())
    const tabs = screen.getAllByRole('tab')
    const strip = layOut(tabs)
    fireEvent.pointerDown(tabs[0], { clientX: 50, pointerId: 1 })
    fireEvent.pointerMove(strip, { clientX: 120 })
    expect(screen.getAllByRole('tab')[0].style.transform).toBe('translateX(70px)')
    fireEvent.pointerCancel(strip)
    expect(screen.getAllByRole('tab')[0].style.transform).toBe('')
  })

  it('does not start a drag from the close button', () => {
    seed(['chat-1', 'chat-2'], 0)
    wrap(makeStore())
    const tabs = screen.getAllByRole('tab')
    const strip = layOut(tabs)
    mockNavigate.mockClear()
    fireEvent.pointerDown(screen.getAllByLabelText('Close tab')[1], { clientX: 190, pointerId: 1 })
    fireEvent.pointerMove(strip, { clientX: 300 })
    expect(screen.getAllByRole('tab')[1].style.transform).toBe('')
    expect(mockNavigate).not.toHaveBeenCalled()
  })
})
