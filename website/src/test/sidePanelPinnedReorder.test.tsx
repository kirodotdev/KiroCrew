/**
 * The side panel's pinned views (Changes / Artifacts / Files) reorder among
 * themselves by drag, and the order is one per browser (`pinnedViewOrder.ts`).
 *
 * jsdom has no layout, so framer never measures a neighbour to swap with and a
 * real drag cannot complete here. These cases pin the parts that decide the
 * result instead: the order helpers, the strip following a stored order (the
 * write a finished drag makes), the pinned group's `onReorder` storing what it
 * is handed, the press that arms a drag on a pinned chip, and the two checks
 * that used to assume Changes is always first.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, renderHook, act, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { motionValue } from 'framer-motion'
import { createTestStore } from './helpers'

vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../components/DiffPanel', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/ArtifactPanel', () => ({ default: () => null }))
vi.mock('../pages/chat/FolderPanel', () => ({ default: () => null }))
vi.mock('../components/WebPreviewPanel', () => ({ default: () => null }))
vi.mock('../components/McpAppFrame', () => ({ default: () => null }))
vi.mock('../components/LazyCliPanel', () => ({ default: () => null }))
vi.mock('../components/terminalSessions', () => ({
  disposeTerminalSession: vi.fn(),
  useDeleteTerminalSession: () => ({ mutate: vi.fn() }),
}))
vi.mock('../utils/terminalRegistry', () => ({
  useTerminalEnabled: () => false,
  useTerminalTitle: () => 'Terminal',
}))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))
// The real Reorder.Group, which also hands the test the pinned group's own
// `onReorder`: the call a finished drag makes, which jsdom cannot finish.
const pinnedGroup = vi.hoisted(() => ({ onReorder: null as null | ((ids: string[]) => void) }))
vi.mock('framer-motion', async importOriginal => {
  const actual = await importOriginal<typeof import('framer-motion')>()
  const React = await import('react')
  const Group = React.forwardRef<HTMLElement, Record<string, unknown>>((props, ref) => {
    if (props['data-testid'] === 'side-panel-pinned-views') pinnedGroup.onReorder = props.onReorder as (ids: string[]) => void
    return React.createElement(actual.Reorder.Group as never, { ...props, ref })
  })
  return { ...actual, Reorder: { ...actual.Reorder, Group } }
})

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as never

import SidePanel from '../pages/chat/SidePanel'
import { PINNED_VIEWS, usePanelTabs, offerPanelView, __resetPanelTabs, type PanelTab } from '../hooks/usePanelTabs'
import {
  PINNED_VIEW_ORDER_KEY, isDefaultPinnedViewOrder, resetPinnedViewOrder,
  resolvePinnedViewOrder, usePinnedViewOrder, writePinnedViewOrder,
} from '../pages/chat/pinnedViewOrder'
import { usePinnedViews } from '../pages/chat/usePinnedViews'
import { useDrawerSwipe } from '../hooks/useDrawerSwipe'
import { registerPanelTabs } from '../hooks/panelTabRegistry'
import { LONG_PRESS_MS } from '../hooks/useLongPressReorder'

function touch(type: 'touchstart' | 'touchmove', clientX: number, timeStamp: number): TouchEvent {
  const e = new TouchEvent(type, { bubbles: true, touches: [{ clientX, clientY: 0 } as Touch] })
  Object.defineProperty(e, 'timeStamp', { value: timeStamp })
  return e
}

const LABEL: Record<string, string> = { changes: 'Changes', artifacts: 'Artifacts', files: 'Files' }

function Harness() {
  const tabsCtl = usePanelTabs('slot-a')
  return <SidePanel tabsCtl={tabsCtl} slot="slot-a" onFileSave={async () => {}} onClose={() => {}} />
}

function renderPanel() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <Provider store={createTestStore()}>
        <Harness />
      </Provider>
    </QueryClientProvider>,
  )
}

const chipNames = () => screen.getAllByRole('tab').map(el => el.getAttribute('aria-label'))

// The order store reads storage on every snapshot, so clearing it resets the
// stored order. An order storage refused lives in module state, which the
// setup's registered reset (`__resetPinnedViewOrderForTests`) clears before each test.
beforeEach(() => { localStorage.clear(); __resetPanelTabs(); pinnedGroup.onReorder = null })
afterEach(() => { vi.useRealTimers() })

describe('pinned view order helpers', () => {
  it('reads a missing or corrupt value as the default order', () => {
    expect(resolvePinnedViewOrder(null)).toEqual(PINNED_VIEWS)
    expect(resolvePinnedViewOrder('not json')).toEqual(PINNED_VIEWS)
    expect(resolvePinnedViewOrder('{"a":1}')).toEqual(PINNED_VIEWS)
  })

  it('keeps a stored order, drops unknown and repeated ids, and appends a missing view', () => {
    expect(resolvePinnedViewOrder('["files","changes","artifacts"]')).toEqual(['files', 'changes', 'artifacts'])
    expect(resolvePinnedViewOrder('["files","logs","files",7]')).toEqual(['files', 'changes', 'artifacts'])
  })

  it('puts a drag of the visible views back into their slots, leaving a hidden one in place', () => {
    // The Members page withholds Changes: the drag sees only Artifacts and Files.
    const a = renderHook(() => usePinnedViewOrder())
    act(() => a.result.current[1](['files', 'artifacts']))
    expect(a.result.current[0]).toEqual(['changes', 'files', 'artifacts'])
    act(() => writePinnedViewOrder(['artifacts', 'changes', 'files']))
    act(() => a.result.current[1](['files', 'artifacts']))
    expect(a.result.current[0]).toEqual(['files', 'changes', 'artifacts'])
  })

  it('ignores a drag list that is not made of the stored views', () => {
    const a = renderHook(() => usePinnedViewOrder())
    act(() => a.result.current[1](['files', 'summary']))
    expect(a.result.current[0]).toEqual(['changes', 'artifacts', 'files'])
    expect(localStorage.getItem(PINNED_VIEW_ORDER_KEY)).toBeNull()
  })

  it('persists a reorder and hands every reader the new order', () => {
    const a = renderHook(() => usePinnedViewOrder())
    const b = renderHook(() => usePinnedViewOrder())
    act(() => a.result.current[1](['files', 'changes', 'artifacts']))
    expect(b.result.current[0]).toEqual(['files', 'changes', 'artifacts'])
    expect(JSON.parse(localStorage.getItem(PINNED_VIEW_ORDER_KEY) ?? 'null')).toEqual(['files', 'changes', 'artifacts'])
  })

  it('forgets a dragged order on reset, so every reader gets the default back', () => {
    const a = renderHook(() => usePinnedViewOrder())
    act(() => a.result.current[1](['files', 'changes', 'artifacts']))
    expect(isDefaultPinnedViewOrder(a.result.current[0])).toBe(false)
    act(() => resetPinnedViewOrder())
    expect(a.result.current[0]).toEqual(PINNED_VIEWS)
    expect(isDefaultPinnedViewOrder(a.result.current[0])).toBe(true)
    expect(localStorage.getItem(PINNED_VIEW_ORDER_KEY)).toBeNull()
  })

  it('keeps a drag that storage refused to save for every reader, until a reset', () => {
    const a = renderHook(() => usePinnedViewOrder())
    const b = renderHook(() => usePinnedViewOrder())
    // Private mode or a disabled store: every write throws.
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('denied', 'SecurityError') })
    vi.spyOn(console, 'warn').mockImplementation(() => {}) // safeSetItem's dev warning
    act(() => a.result.current[1](['files', 'changes', 'artifacts']))
    expect(localStorage.getItem(PINNED_VIEW_ORDER_KEY)).toBeNull()
    expect(a.result.current[0]).toEqual(['files', 'changes', 'artifacts'])
    expect(b.result.current[0]).toEqual(['files', 'changes', 'artifacts'])
    act(() => resetPinnedViewOrder())
    expect(b.result.current[0]).toEqual(PINNED_VIEWS)
  })
})

describe('the side panel strip follows the pinned order', () => {
  it('renders the pinned chips in a stored order', () => {
    localStorage.setItem(PINNED_VIEW_ORDER_KEY, JSON.stringify(['files', 'changes', 'artifacts']))
    renderPanel()
    expect(chipNames()).toEqual([LABEL.files, LABEL.changes, LABEL.artifacts])
  })

  it('moves the chips when a drag stores a new order', () => {
    renderPanel()
    expect(chipNames()).toEqual([LABEL.changes, LABEL.artifacts, LABEL.files])
    act(() => writePinnedViewOrder(['artifacts', 'files', 'changes']))
    expect(chipNames()).toEqual([LABEL.artifacts, LABEL.files, LABEL.changes])
  })

  it('keeps a pinned edition tab after the block in a stored order, outside the drag', () => {
    registerPanelTabs([{ id: 'notes', title: () => 'Notes', menuLabel: () => 'Notes', icon: 'Cloud', component: () => null, pinned: true }])
    localStorage.setItem(PINNED_VIEW_ORDER_KEY, JSON.stringify(['files', 'changes', 'artifacts']))
    renderPanel()
    const names = chipNames()
    expect(names).toHaveLength(PINNED_VIEWS.length + 1)
    expect(names.slice(0, PINNED_VIEWS.length)).toEqual([LABEL.files, LABEL.changes, LABEL.artifacts])
    expect(names[PINNED_VIEWS.length]).toMatch(/Notes/)
    expect(within(screen.getByTestId('side-panel-pinned-views')).getAllByRole('tab')).toHaveLength(PINNED_VIEWS.length)
  })

  it("stores the order the pinned group's onReorder hands over, as a finished drag does", () => {
    renderPanel()
    expect(pinnedGroup.onReorder).toBeTypeOf('function')
    act(() => pinnedGroup.onReorder!(['artifacts', 'changes', 'files']))
    expect(JSON.parse(localStorage.getItem(PINNED_VIEW_ORDER_KEY) ?? 'null')).toEqual(['artifacts', 'changes', 'files'])
    expect(chipNames()).toEqual([LABEL.artifacts, LABEL.changes, LABEL.files])
  })

  it('follows a drag made in another browser tab, so a later drag here starts from it', () => {
    renderPanel()
    expect(chipNames()).toEqual([LABEL.changes, LABEL.artifacts, LABEL.files])
    // Another tab's write: storage changes, and only a `storage` event says so.
    const next = JSON.stringify(['artifacts', 'changes', 'files'])
    act(() => {
      localStorage.setItem(PINNED_VIEW_ORDER_KEY, next)
      window.dispatchEvent(new StorageEvent('storage', { key: PINNED_VIEW_ORDER_KEY, newValue: next }))
    })
    expect(chipNames()).toEqual([LABEL.artifacts, LABEL.changes, LABEL.files])
    // A `localStorage.clear()` in the other tab brings back the default order.
    act(() => {
      localStorage.clear()
      window.dispatchEvent(new StorageEvent('storage', { key: null }))
    })
    expect(chipNames()).toEqual([LABEL.changes, LABEL.artifacts, LABEL.files])
  })

  it("leaves another browser tab's newer save of a chat's strip alone when only the order changes", () => {
    vi.useFakeTimers()
    const slot = 'slot-x'
    const key = `mc-panel-tabs:${slot}`
    const hook = renderHook(() => {
      const tabsCtl = usePanelTabs(slot)
      usePinnedViews({ tabsCtl, slot, panelHidden: false, pinSummary: false, summaryOn: false, summaryWithheld: false })
      return tabsCtl
    })
    act(() => { vi.advanceTimersByTime(400) }) // this tab's first save of the strip
    // Another browser tab on the same chat opens a file there and saves the strip.
    const saved = JSON.parse(localStorage.getItem(key) ?? 'null') as { tabs: PanelTab[]; activeId: string | null }
    saved.tabs.push({ id: 'file:/repo/a.ts', kind: 'file', title: 'a.ts', path: '/repo/a.ts' })
    saved.activeId = 'file:/repo/a.ts'
    const newer = JSON.stringify(saved)
    localStorage.setItem(key, newer)
    // Then it drags the pinned tabs in another chat, and this tab hears the order.
    const order = JSON.stringify(['files', 'changes', 'artifacts'])
    act(() => {
      localStorage.setItem(PINNED_VIEW_ORDER_KEY, order)
      window.dispatchEvent(new StorageEvent('storage', { key: PINNED_VIEW_ORDER_KEY, newValue: order }))
    })
    expect(hook.result.current.tabs.map(t => t.id)).toEqual(['files', 'changes', 'artifacts'])
    act(() => { vi.advanceTimersByTime(400) })
    // This tab's copy has no file tab. Saving it for the order would drop the file.
    expect(localStorage.getItem(key)).toBe(newer)
  })

  it('arms a drag on a pinned chip from a primary press, and keeps it unclosable', () => {
    renderPanel()
    const item = screen.getByTestId('side-panel-pinned-chip-files')
    fireEvent.pointerDown(item, { clientX: 150, clientY: 10, pointerId: 1, button: 0, pointerType: 'mouse' })
    expect(item.getAttribute('data-dragging')).toBe('true')
    fireEvent.pointerUp(window, { clientX: 150, clientY: 10, pointerId: 1, pointerType: 'mouse' })
    expect(item.getAttribute('data-dragging')).toBeNull()
    expect(item.querySelectorAll('button')).toHaveLength(0)
  })

  it('keeps the pinned menu shut on a right-click during a mouse drag', () => {
    renderPanel()
    const item = screen.getByTestId('side-panel-pinned-chip-files')
    fireEvent.pointerDown(item, { clientX: 150, clientY: 10, pointerId: 1, button: 0, pointerType: 'mouse' })
    expect(item.getAttribute('data-dragging')).toBe('true')
    fireEvent.contextMenu(item)
    expect(screen.queryByRole('menu')).toBeNull()
    fireEvent.pointerUp(window, { clientX: 150, clientY: 10, pointerId: 1, pointerType: 'mouse' })
    // With the drag dropped, the same right-click opens the menu.
    fireEvent.contextMenu(item)
    expect(screen.getByRole('menu')).toBeTruthy()
  })

  it('opens the pinned menu on a Ctrl+click, which macOS sends as a primary press that arms a drag', () => {
    renderPanel()
    const item = screen.getByTestId('side-panel-pinned-chip-files')
    fireEvent.pointerDown(item, { clientX: 150, clientY: 10, pointerId: 1, button: 0, pointerType: 'mouse', ctrlKey: true })
    expect(item.getAttribute('data-dragging')).toBe('true')
    fireEvent.contextMenu(item, { ctrlKey: true })
    expect(screen.getByRole('menu')).toBeTruthy()
  })

  it("holds Android's long-press contextmenu off a pinned chip before the drag arms", () => {
    renderPanel()
    const item = screen.getByTestId('side-panel-pinned-chip-files')
    fireEvent.pointerDown(item, { clientX: 150, clientY: 10, pointerId: 1, button: 0, pointerType: 'touch' })
    expect(item.getAttribute('data-dragging')).toBeNull() // the 450 ms hold has not armed yet
    // Not swallowed, Android cancels the touch and the hold never arms a drag.
    // fireEvent returns false when a handler prevented the default.
    expect(fireEvent.contextMenu(item)).toBe(false)
    expect(screen.queryByRole('menu')).toBeNull()
    fireEvent.pointerUp(window, { clientX: 150, clientY: 10, pointerId: 1, pointerType: 'touch' })
    fireEvent.contextMenu(item)
    expect(screen.getByRole('menu')).toBeTruthy()
  })

  it('offers Reset tab order disabled while the pinned tabs keep the default order', () => {
    renderPanel()
    fireEvent.contextMenu(screen.getByTestId('side-panel-pinned-chip-artifacts'))
    expect(screen.getByRole('menuitem', { name: 'Reset tab order' })).toHaveAttribute('data-disabled')
  })

  it('puts a dragged order back to the default from a touch hold lifted in place', () => {
    localStorage.setItem(PINNED_VIEW_ORDER_KEY, JSON.stringify(['files', 'changes', 'artifacts']))
    renderPanel()
    expect(chipNames()).toEqual([LABEL.files, LABEL.changes, LABEL.artifacts])
    vi.useFakeTimers()
    const item = screen.getByTestId('side-panel-pinned-chip-files')
    fireEvent.pointerDown(item, { clientX: 20, clientY: 10, pointerId: 1, button: 0, pointerType: 'touch' })
    act(() => { vi.advanceTimersByTime(LONG_PRESS_MS) })
    expect(item.getAttribute('data-dragging')).toBe('true')
    expect(screen.queryByRole('menu')).toBeNull()
    // The lift opens the menu while the drag is still armed.
    fireEvent.pointerUp(window, { clientX: 20, clientY: 10, pointerId: 1, pointerType: 'touch' })
    const reset = screen.getByRole('menuitem', { name: 'Reset tab order' })
    expect(reset).not.toHaveAttribute('data-disabled')
    fireEvent.click(reset)
    expect(chipNames()).toEqual([LABEL.changes, LABEL.artifacts, LABEL.files])
    expect(localStorage.getItem(PINNED_VIEW_ORDER_KEY)).toBeNull()
  })

  it('keeps the open panel still under a touch drag that starts on a pinned chip', () => {
    // The mobile side panel closes on a rightward swipe bound on an ancestor.
    // That drawer reads the touch at touchstart, before the hold arms a reorder.
    const { container } = renderPanel()
    Object.defineProperty(window, 'innerWidth', { writable: true, value: 400 })
    const x = motionValue(0)
    renderHook(() => useDrawerSwipe({ current: container }, {
      enabled: true, side: 'right', open: true, x, onGestureOpen: vi.fn(), onSettle: vi.fn(),
    }))
    const chip = screen.getByTestId('side-panel-pinned-chip-files')
    act(() => {
      chip.dispatchEvent(touch('touchstart', 200, 0))
      chip.dispatchEvent(touch('touchmove', 240, 16))
    })
    expect(x.get()).toBe(0)
    // The same drag on the strip outside the pinned group still moves the panel.
    const strip = screen.getByTestId('side-panel-strip')
    act(() => {
      strip.dispatchEvent(touch('touchstart', 200, 32))
      strip.dispatchEvent(touch('touchmove', 240, 48))
    })
    expect(x.get()).toBeGreaterThan(0)
  })
})

describe('checks that assumed Changes leads the block', () => {
  it('reads Summary ahead of a reordered block as still pinned while the flag loads', () => {
    const tabs = ['summary', 'files', 'changes', 'artifacts'].map(id => ({ id, kind: id, title: id }) as PanelTab)
    const tabsCtl = { tabs, syncPinned: vi.fn(), openView: vi.fn() }
    const { result } = renderHook(() => usePinnedViews({
      tabsCtl, slot: 's', panelHidden: false, pinSummary: true, summaryOn: undefined, summaryWithheld: false,
    }))
    expect(result.current.summaryPinned).toBe(true)
  })

  it('lets a conductor chat land on the Board when a reordered block wrote the first focus', () => {
    const slot = 'crew'
    const hook = renderHook(() => usePanelTabs(slot, []))
    // syncPinned writes the block's first view as the focus nobody picked.
    act(() => hook.result.current.syncPinned(['files', 'changes', 'artifacts']))
    expect(hook.result.current.activeId).toBe('files')
    act(() => offerPanelView(slot, 'workers'))
    expect(hook.result.current.activeId).toBe('workers')
  })

  it('still reads a Changes focus written before the reorder as one nobody picked', () => {
    const slot = 'older'
    const hook = renderHook(() => usePanelTabs(slot, []))
    act(() => hook.result.current.syncPinned([...PINNED_VIEWS]))
    expect(hook.result.current.activeId).toBe('changes')
    // The person drags Files first; the stored focus stays on Changes.
    act(() => hook.result.current.syncPinned(['files', 'changes', 'artifacts']))
    expect(hook.result.current.activeId).toBe('changes')
    act(() => offerPanelView(slot, 'pins'))
    expect(hook.result.current.activeId).toBe('pins')
  })

  it('reads a written Files focus as one nobody picked after Reset tab order moves Changes first', () => {
    const slot = 'reset'
    const hook = renderHook(() => usePanelTabs(slot, []))
    act(() => hook.result.current.syncPinned(['files', 'changes', 'artifacts']))
    expect(hook.result.current.activeId).toBe('files')
    // Reset tab order, here or in another browser tab; the stored focus stays on Files.
    act(() => hook.result.current.syncPinned([...PINNED_VIEWS]))
    expect(hook.result.current.tabs.map(t => t.id)).toEqual([...PINNED_VIEWS])
    expect(hook.result.current.activeId).toBe('files')
    act(() => offerPanelView(slot, 'workers'))
    expect(hook.result.current.activeId).toBe('workers')
  })

  it('keeps a pinned view the person picked after the written focus', () => {
    const slot = 'picked'
    const hook = renderHook(() => usePanelTabs(slot, []))
    act(() => hook.result.current.syncPinned(['files', 'changes', 'artifacts']))
    act(() => hook.result.current.setActive('artifacts'))
    act(() => hook.result.current.syncPinned([...PINNED_VIEWS]))
    act(() => offerPanelView(slot, 'workers'))
    expect(hook.result.current.activeId).toBe('artifacts')
  })
})
