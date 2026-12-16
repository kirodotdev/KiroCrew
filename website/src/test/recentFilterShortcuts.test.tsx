import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act } from '@testing-library/react'
import { useKeyboardShortcuts } from '../hooks/useKeyboardShortcuts'
import {
  DEFAULT_PANEL_TOGGLE_BINDINGS,
  PANEL_TOGGLE_IDS,
  PANEL_TOGGLE_SHORTCUTS_KEY,
  RECENT_FILTER_EVENT,
  requestRecentFilter,
  type RecentFilterRequest,
} from '../lib/panelToggleShortcuts'
import { useSessionStatusFilters } from '../pages/chat-sidebar/filters'
import { RECENT_WINDOW_LS_KEY } from '../pages/chat-sidebar/persistence'
import type { SessionFilterKey } from '../pages/chat-sidebar/types'
import { renderHookWithProviders, createTestStore } from './helpers'

/* The Recent filter shortcuts (#49980): three Settings > Shortcuts rows that set
   the session list's Recent filter to 1 day, to 7 days, or off. Both halves run:
   the page keydown handler asks, the session list's filter hook answers. Ctrl is
   the primary modifier in this environment, as in the other panel-toggle tests. */

const DAY = 24 * 60 * 60 * 1000

beforeEach(() => localStorage.clear())

describe('Recent filter shortcut ids', () => {
  it('ship unbound and sort before terminal-clear', () => {
    for (const id of ['recent-day', 'recent-week', 'recent-off'] as const) {
      expect(DEFAULT_PANEL_TOGGLE_BINDINGS[id]).toBeNull()
    }
    expect(PANEL_TOGGLE_IDS[PANEL_TOGGLE_IDS.length - 1]).toBe('terminal-clear')
  })
})

describe('keydown handler', () => {
  const seen: (number | null)[] = []
  const take = (e: Event) => { seen.push((e as CustomEvent<RecentFilterRequest>).detail.windowMs); e.preventDefault() }
  afterEach(() => { window.removeEventListener(RECENT_FILTER_EVENT, take); seen.length = 0 })

  const bind = () => localStorage.setItem(PANEL_TOGGLE_SHORTCUTS_KEY, JSON.stringify({
    'recent-day': { key: '1', mod: true, shift: true },
    'recent-week': { key: '7', mod: true, shift: true },
    'recent-off': { key: '0', mod: true, shift: true },
  }))
  const setup = () => renderHookWithProviders(() => useKeyboardShortcuts({ onToggleShortcutsModal: vi.fn(), onNewChat: vi.fn() }), { store: createTestStore() })
  const press = (digit: string, target: EventTarget = document) =>
    !target.dispatchEvent(new KeyboardEvent('keydown', { key: digit, code: `Digit${digit}`, ctrlKey: true, shiftKey: true, cancelable: true, bubbles: true }))

  it('asks the session list for the bound window and claims the key it answers', () => {
    bind()
    window.addEventListener(RECENT_FILTER_EVENT, take)
    setup()
    expect(press('1')).toBe(true)
    expect(press('7')).toBe(true)
    expect(press('0')).toBe(true)
    expect(seen).toEqual([DAY, 7 * DAY, null])
  })

  it('leaves the key alone when no session list answers', () => {
    bind()
    setup()
    expect(press('7')).toBe(false)
  })

  it('does nothing while unbound', () => {
    window.addEventListener(RECENT_FILTER_EVENT, take)
    setup()
    expect(press('7')).toBe(false)
    expect(seen).toEqual([])
  })

  it('yields to a terminal', () => {
    bind()
    window.addEventListener(RECENT_FILTER_EVENT, take)
    setup()
    const term = document.createElement('div')
    term.className = 'xterm'
    const input = document.createElement('textarea')
    term.appendChild(input)
    document.body.appendChild(term)
    try {
      expect(press('7', input)).toBe(false)
      expect(seen).toEqual([])
    } finally {
      term.remove()
    }
  })
})

describe('session list answer', () => {
  function setupFilters() {
    const enableFilter = vi.fn<(key: SessionFilterKey) => void>()
    const disableFilter = vi.fn<(key: SessionFilterKey) => void>()
    const { result } = renderHookWithProviders(() => useSessionStatusFilters({
      activeFilters: new Set<SessionFilterKey>(),
      pausedFilters: new Set<SessionFilterKey>(),
      enableFilter,
      disableFilter,
      localSlots: [],
    }), { store: createTestStore() })
    return { result, enableFilter, disableFilter }
  }

  it('picks the window and turns the filter on, as the menu preset does', () => {
    const { result, enableFilter } = setupFilters()
    let claimed = false
    act(() => { claimed = requestRecentFilter(7 * DAY) })
    expect(claimed).toBe(true)
    expect(result.current.recentWindowMs).toBe(7 * DAY)
    expect(localStorage.getItem(RECENT_WINDOW_LS_KEY)).toBe(String(7 * DAY))
    expect(enableFilter).toHaveBeenCalledWith('recent')
  })

  it('turns the filter off and keeps the window', () => {
    const { result, disableFilter } = setupFilters()
    const before = result.current.recentWindowMs
    act(() => { requestRecentFilter(null) })
    expect(disableFilter).toHaveBeenCalledWith('recent')
    expect(result.current.recentWindowMs).toBe(before)
  })
})
