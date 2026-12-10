/**
 * The session tab strip draws each tab's title and status, nothing else from
 * the store. Its host, the chat page, re-renders on every row write of any
 * session and on every streamed frame of the open chat, so the strip's tabs
 * (framer `Reorder.Item`s, which measure their layout on each render) must not
 * re-render for a write or a host render that changes nothing a tab draws.
 */
import { useCallback, useReducer } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import { Provider } from 'react-redux'
import { createTestStore } from './helpers'
import { useAppSelector } from '../store'
import { markSlotRead, markSlotUnread, sseSlotPatch } from '../store/dashboardSlice'
import { useSessionTabs } from '../hooks/useSessionTabs'
import type { ChatSlot } from '../types'

let tabRenders = 0
vi.mock('../hooks/useLongPressReorder', async (importOriginal) => {
  const real = await importOriginal<typeof import('../hooks/useLongPressReorder')>()
  return {
    ...real,
    useLongPressReorder: (...args: Parameters<typeof real.useLongPressReorder>) => {
      tabRenders++
      return real.useLongPressReorder(...args)
    },
  }
})

import SessionTabStrip from '../components/SessionTabStrip'

const TABS = ['slot-1', 'slot-x1', 'slot-x2']

function slotsFor(n: number): ChatSlot[] {
  return Array.from({ length: n }, (_, i) => ({
    key: i === 0 ? 'slot-1' : `slot-x${i}`,
    title: i === 0 ? 'Open chat' : `Session ${i}`,
    running: i === 0,
  }) as unknown as ChatSlot)
}

let rerenderPage = () => {}

/** The chat page's wiring: it reads the whole slot list and owns the tab set. */
function Page() {
  const slots = useAppSelector(s => s.dashboard.slots)
  const [, bump] = useReducer((x: number) => x + 1, 0)
  rerenderPage = bump
  const tabs = useSessionTabs(undefined, 'slot-1', slots, true)
  const onSelect = useCallback(() => {}, [])
  // The chat page's tab close callback depends on the whole tabs object.
  const onClose = useCallback((key: string) => { tabs.closeTab(key) }, [tabs])
  return (
    <SessionTabStrip tabs={tabs.tabs} pinned={tabs.pinned} activeKey="slot-1" cue={tabs.cue}
      onSelect={onSelect} onClose={onClose} onReorder={tabs.reorderTabs} onTogglePin={tabs.togglePin} />
  )
}

function mount(sessions: number) {
  localStorage.setItem('mc-session-tabs-chat', JSON.stringify(TABS))
  const defaults = createTestStore().getState()
  const store = createTestStore({
    dashboard: { ...defaults.dashboard, slots: slotsFor(sessions), unreadSlots: [], slotsLoaded: true },
  })
  render(<Provider store={store}><Page /></Provider>)
  expect(screen.getAllByRole('tab')).toHaveLength(TABS.length)
  tabRenders = 0
  return store
}

/** Twenty events, each its own task, as socket frames are. */
async function twenty(fn: (f: number) => void) {
  for (let f = 0; f < 20; f++) await act(async () => { fn(f) })
}

/** The row the last write landed on, so a zero count is never a write that missed. */
function lastMessageOf(store: ReturnType<typeof mount>, key: string) {
  return store.getState().dashboard.slots.find(s => s.key === key)?.last_message
}

describe('SessionTabStrip and writes it does not draw', () => {
  beforeEach(() => { localStorage.clear() })

  it.each([20, 100, 300])('renders no tab on a row write of a session no tab shows (%i sessions)', async (n) => {
    const store = mount(n)
    await twenty(f => store.dispatch(sseSlotPatch({ slots: [{ key: `slot-x${n - 1}`, running: f % 2 === 0, last_message: `m${f}` }] })))
    expect(lastMessageOf(store, `slot-x${n - 1}`)).toBe('m19')
    expect(tabRenders).toBe(0)
  })

  it('renders no tab on an unread flip of a session no tab shows', async () => {
    const store = mount(100)
    await twenty(f => store.dispatch(f % 2 === 0 ? markSlotUnread('slot-x99') : markSlotRead('slot-x99')))
    await act(async () => { store.dispatch(markSlotUnread('slot-x99')) })
    expect(store.getState().dashboard.unreadSlots).toContain('slot-x99')
    expect(tabRenders).toBe(0)
  })

  it('renders no tab when the page re-renders around it, as on every streamed frame', async () => {
    mount(100)
    await twenty(() => rerenderPage())
    expect(tabRenders).toBe(0)
  })

  it('renders no tab on a write to a tab session that changes nothing a tab draws', async () => {
    const store = mount(100)
    await twenty(f => store.dispatch(sseSlotPatch({ slots: [{ key: 'slot-x1', last_message: `m${f}` }] })))
    expect(lastMessageOf(store, 'slot-x1')).toBe('m19')
    expect(tabRenders).toBe(0)
  })

  it('still redraws a tab whose title or status changes', async () => {
    const store = mount(100)
    await act(async () => { store.dispatch(sseSlotPatch({ slots: [{ key: 'slot-x1', title: 'Renamed' }] })) })
    expect(screen.getByTestId('session-tab-slot-x1').textContent).toContain('Renamed')
    const status = () => screen.getByTestId('session-tab-slot-x2').querySelector('[data-testid^="session-tab-status-"]')?.getAttribute('data-testid')
    expect(status()).toBe('session-tab-status-idle')
    await act(async () => { store.dispatch(sseSlotPatch({ slots: [{ key: 'slot-x2', running: true }] })) })
    expect(status()).toBe('session-tab-status-running')
    await act(async () => { store.dispatch(sseSlotPatch({ slots: [{ key: 'slot-x2', running: false }] })) })
    await act(async () => { store.dispatch(markSlotUnread('slot-x2')) })
    expect(status()).toBe('session-tab-status-unread')
  })
})
