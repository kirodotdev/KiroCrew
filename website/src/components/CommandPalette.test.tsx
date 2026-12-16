import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent, act, cleanup, renderHook, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
)

/**
 * Tests for the Search Everywhere palette:
 *  - {@link useCommandPalette} global trigger (⌘K / Ctrl+K, with opt-in double-Shift), and
 *  - the {@link CommandPalette} modal's open render, Tab tab-scoping, Enter
 *    activation, and close paths (Escape wiring + close button + row click).
 *
 * The four provider hooks and the shared {@link useListKeyboardNav} hook are
 * mocked so the modal renders without Redux / React-Query / Router / the
 * (separately-tested) keyboard-nav machinery. The mocks return STABLE objects
 * so the palette's search/register effects don't loop on changing identities.
 */

const H = vi.hoisted(() => {
  const onActivateAll = vi.fn()
  const onActivateSess = vi.fn()
  // Stable §2 Enter-matrix sinks (paletteActions). Hoisted so the insert-token
  // branch's composer-insert (`enterInsertOrNewSession`) and new-session
  // (`newSessionWithToken`) calls are assertable across re-renders.
  const enterInsertOrNewSession = vi.fn()
  const newSessionWithToken = vi.fn()
  const navigate = vi.fn()
  const storeState = {
    dashboard: { slots: [] as Array<Record<string, unknown>>, unreadSlots: [] as string[] },
    chat: {
      slotStatusDetail: {} as Record<
        string,
        { kind: string; purpose?: string; label?: string; ts: number; toolName?: string }
      >,
      slotRun: {} as Record<string, { state: string }>,
    },
  }
  const onActivateRecent = vi.fn()
  const allResult = {
    id: 'all:1',
    providerId: 'all',
    title: 'All Result',
    subtitle: 'all sub',
    icon: null,
    score: 10,
    indices: [] as number[],
    onActivate: onActivateAll,
  }
  const sessResult = {
    id: 'sessions:1',
    providerId: 'sessions',
    title: 'Session Result',
    subtitle: 'sess sub',
    icon: null,
    score: 10,
    indices: [] as number[],
    onActivate: onActivateSess,
  }
  const recentResult = {
    id: 'recents:cur:chat-1',
    providerId: 'recents',
    title: 'Recent Session',
    subtitle: 'last message preview',
    icon: null,
    score: 0,
    indices: [] as number[],
    groupLabel: 'Current',
    onActivate: onActivateRecent,
    // Optional preview hook; the Alt+Enter IME-guard test installs a spy here.
    onAltActivate: undefined as (() => void) | undefined,
  }
  const allProvider = { id: 'all', label: 'All', icon: null, search: vi.fn(async () => [allResult]) }
  const sessionsProvider = {
    id: 'sessions',
    label: 'Sessions',
    icon: null,
    // Mirrors the real provider's declared minimum (SESSIONS_MIN_QUERY_CHARS);
    // the declared-equals-enforced pin lives in sessionsProvider.test.ts.
    minQueryChars: 2,
    search: vi.fn(async () => [sessResult]),
  }
  const pagesProvider = { id: 'pages', label: 'Pages', icon: null, search: vi.fn(() => []) }
  const actionsProvider = { id: 'actions', label: 'Actions', icon: null, search: vi.fn(() => []) }
  // P1 providers (Knowledge · Skills · Prompts) — wired into CommandPalette as
  // direct hooks. Mock them with stable, empty-search providers
  // so the modal renders without React-Query / Router (matching the P0 mocks).
  const knowledgeProvider = { id: 'knowledge', label: 'Knowledge', icon: null, search: vi.fn(() => []) }
  const skillsProvider = { id: 'skills', label: 'Skills', icon: null, search: vi.fn(() => []), scope: '' }
  const promptsProvider = { id: 'prompts', label: 'Prompts', icon: null, search: vi.fn(() => []) }
  const artifactsProvider = { id: 'artifacts', label: 'Artifacts', icon: null, search: vi.fn(() => []) }
  const recentsProvider = { id: 'recents', label: 'Recent', icon: null, search: vi.fn(async () => [recentResult]) }
  const settingsProvider = { id: 'settings', label: 'Settings', icon: null, search: vi.fn(() => []) }
  const appsProvider = { id: 'apps', label: 'Apps', icon: null, search: vi.fn(async () => []) }
  // Stable return for the mocked keyboard-nav hook (constant identities avoid
  // re-render loops in the palette's effects). `claimKey` defaults to "not
  // composing" so the keyboard tests exercise the palette's own branches; the
  // IME-guard test flips it per call.
  const navReturn = {
    selected: 0,
    setSelected: vi.fn(),
    selectedRef: { current: 0 },
    itemRefs: { current: [] as (HTMLElement | null)[] },
    claimKey: vi.fn(() => true),
  }
  const nav = {
    current: null as null | {
      onChoose?: (i: number, withModifier?: boolean) => void
      onClose?: () => void
      onAltEnter?: (i: number) => boolean
    },
  }
  return {
    onActivateAll,
    onActivateSess,
    onActivateRecent,
    navigate,
    storeState,
    recentResult,
    enterInsertOrNewSession,
    newSessionWithToken,
    allResult,
    sessResult,
    allProvider,
    sessionsProvider,
    // Every openSessionsKey the palette handed useSessionsProvider, in order.
    sessionsOpenKeys: [] as Array<string | undefined>,
    pagesProvider,
    actionsProvider,
    knowledgeProvider,
    skillsProvider,
    promptsProvider,
    artifactsProvider,
    recentsProvider,
    settingsProvider,
    appsProvider,
    navReturn,
    nav,
  }
})

vi.mock('../hooks/useListKeyboardNav', () => ({
  useListKeyboardNav: (args: {
    onChoose?: (i: number, withModifier?: boolean) => void
    onClose?: () => void
    onAltEnter?: (i: number) => boolean
  }) => {
    H.nav.current = args
    return H.navReturn
  },
}))
vi.mock('./commandPalette/providers', () => ({
  registerProvider: vi.fn(),
  getProviders: () => [],
  getProvider: () => undefined,
  _resetProvidersForTest: () => {},
}))
vi.mock('./commandPalette/providers/allAggregator', () => ({ useAllAggregator: () => H.allProvider }))
vi.mock('./commandPalette/providers/sessionsProvider', () => ({
  useSessionsProvider: (opts?: { openSessionsKey?: string }) => {
    H.sessionsOpenKeys.push(opts?.openSessionsKey)
    return H.sessionsProvider
  },
}))
vi.mock('./commandPalette/providers/pagesProvider', () => ({ usePagesProvider: () => H.pagesProvider }))
vi.mock('./commandPalette/providers/actionsProvider', () => ({
  useActionsProvider: () => H.actionsProvider,
}))
vi.mock('./commandPalette/providers/knowledgeProvider', () => ({
  useKnowledgeProvider: () => H.knowledgeProvider,
}))
vi.mock('./commandPalette/providers/skillsProvider', () => ({
  useSkillsProvider: () => H.skillsProvider,
}))
vi.mock('./commandPalette/providers/promptsProvider', () => ({
  usePromptsProvider: () => H.promptsProvider,
}))
vi.mock('./commandPalette/providers/artifactsProvider', () => ({
  useArtifactsProvider: () => H.artifactsProvider,
}))
vi.mock('./commandPalette/providers/recentsProvider', () => ({
  useRecentsProvider: () => H.recentsProvider,
}))
vi.mock('./commandPalette/providers/settingsProvider', () => ({
  useSettingsProvider: () => H.settingsProvider,
}))
vi.mock('./commandPalette/providers/appsProvider', () => ({
  useAppsProvider: () => H.appsProvider,
}))
// usePaletteActions backs the §2 Enter matrix (composer-insert + new-session).
// Return the STABLE hoisted spies CommandPalette consumes so the insert-token
// branch of dispatchEnter is assertable (which sink, with which token); the
// modal still renders without the chat store / router.
vi.mock('./commandPalette/paletteActions', () => ({
  usePaletteActions: () => ({
    enterInsertOrNewSession: H.enterInsertOrNewSession,
    newSessionWithToken: H.newSessionWithToken,
    navigate: H.navigate,
  }),
}))

// The palette reads live slot state (running/approval/pin/unread) to key the
// recents search query. Mock the typed selector hook with a minimal dashboard
// slice so the component renders without the real Redux store.
vi.mock('../store', () => ({
  useAppSelector: (sel: (s: unknown) => unknown) => sel(H.storeState),
}))

/**
 * A contributed overlay whose chunk import is pending until the test settles
 * `promise`, then rejects, the way a chunk hash removed by a deploy does. Stable
 * identity, so a re-render does not remount it.
 */
const failingChunk = vi.hoisted(() => {
  const state = { promise: Promise.resolve() as Promise<void>, settled: false }
  const Overlay = () => {
    if (!state.settled) throw state.promise.then(() => { state.settled = true })
    throw new Error('chunk gone')
  }
  return { state, Overlay }
})
vi.mock('./commandBar/CommandBarOverlay', () => ({
  default: failingChunk.Overlay,
}))

import CommandPalette from './CommandPalette'
import QuickSearchSurface from './QuickSearchSurface'
import { useCommandPalette, DOUBLE_SHIFT_WINDOW_MS } from '../hooks/useCommandPalette'
import { SHORTCUTS_ENABLED_KEY } from '../hooks/useKeyboardShortcuts'
import { QUICK_SEARCH_SHORTCUT_KEY } from '../lib/quickSearchShortcut'
import type { Result } from './commandPalette/types'
import { pressMouse } from '../test/mousePress'

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  H.nav.current = null
  H.storeState.dashboard.slots = []
  H.storeState.dashboard.unreadSlots = []
  H.sessionsOpenKeys.length = 0
  H.storeState.chat.slotStatusDetail = {}
  H.storeState.chat.slotRun = {}
  // localStorage is file-scoped, not per-test: a chat-config write (e.g. the
  // simplifiedToolNames toggle test) would otherwise persist into siblings.
  localStorage.removeItem('mc-chat-config')
  localStorage.removeItem(QUICK_SEARCH_SHORTCUT_KEY)
  queryClient.clear()
})

describe('useCommandPalette — global trigger', () => {
  it('starts closed and ⌘K toggles open ⇄ closed', () => {
    const { result } = renderHook(() => useCommandPalette())
    expect(result.current.open).toBe(false)
    act(() => {
      fireEvent.keyDown(window, { key: 'k', metaKey: true })
    })
    expect(result.current.open).toBe(true)
    act(() => {
      fireEvent.keyDown(window, { key: 'k', metaKey: true })
    })
    expect(result.current.open).toBe(false)
  })

  it('Ctrl+K is an equivalent alias', () => {
    const { result } = renderHook(() => useCommandPalette())
    act(() => {
      fireEvent.keyDown(window, { key: 'k', ctrlKey: true })
    })
    expect(result.current.open).toBe(true)
  })

  it('double-Shift (two bare Shift keydowns) opens when opted in', () => {
    localStorage.setItem(QUICK_SEARCH_SHORTCUT_KEY, JSON.stringify({ mode: 'double-shift' }))
    const { result } = renderHook(() => useCommandPalette())
    act(() => {
      fireEvent.keyDown(window, { key: 'Shift' })
      fireEvent.keyDown(window, { key: 'Shift' })
    })
    expect(result.current.open).toBe(true)
  })

  it('two Shifts spaced BEYOND the double-tap window do not open (accidental tap)', () => {
    localStorage.setItem(QUICK_SEARCH_SHORTCUT_KEY, JSON.stringify({ mode: 'double-shift' }))
    const nowSpy = vi.spyOn(Date, 'now')
    try {
      const { result } = renderHook(() => useCommandPalette())
      // Base off a NON-ZERO timestamp: t=0 collides with the hook's
      // "no pending first tap" sentinel (lastShiftRef.current === 0), which
      // would make the first tap silently fail to arm and pass this test for
      // the wrong reason. With T0 > 0 the first tap genuinely arms.
      const T0 = 1_000
      nowSpy.mockReturnValue(T0)
      act(() => fireEvent.keyDown(window, { key: 'Shift' }))
      // Second tap one window+1ms later — too slow to count as a double-tap.
      nowSpy.mockReturnValue(T0 + DOUBLE_SHIFT_WINDOW_MS + 1)
      act(() => fireEvent.keyDown(window, { key: 'Shift' }))
      expect(result.current.open).toBe(false)
      // …but that slow second tap re-arms as a new first tap: a follow-up tap
      // a real in-window gap later (half the window) still opens, so the
      // gesture stays usable. A 0ms delta here would pass for any window ≥ 0
      // and would not pin the 250ms boundary.
      nowSpy.mockReturnValue(T0 + DOUBLE_SHIFT_WINDOW_MS + 1 + Math.floor(DOUBLE_SHIFT_WINDOW_MS / 2))
      act(() => fireEvent.keyDown(window, { key: 'Shift' }))
      expect(result.current.open).toBe(true)
    } finally {
      nowSpy.mockRestore()
    }
  })

  it('a key pressed between the two Shifts cancels the gesture', () => {
    localStorage.setItem(QUICK_SEARCH_SHORTCUT_KEY, JSON.stringify({ mode: 'double-shift' }))
    const { result } = renderHook(() => useCommandPalette())
    act(() => {
      fireEvent.keyDown(window, { key: 'Shift' })
      fireEvent.keyDown(window, { key: 'a' })
      fireEvent.keyDown(window, { key: 'Shift' })
    })
    expect(result.current.open).toBe(false)
  })

  it('openPalette() and close() drive the open state imperatively', () => {
    const { result } = renderHook(() => useCommandPalette())
    act(() => result.current.openPalette())
    expect(result.current.open).toBe(true)
    act(() => result.current.close())
    expect(result.current.open).toBe(false)
  })
})

describe('useCommandPalette — Enable shortcuts toggle', () => {
  // jsdom localStorage is shared across the file/suite, so a lingering '0'
  // would disable shortcuts for every later test. Always clear the key.
  afterEach(() => localStorage.removeItem(SHORTCUTS_ENABLED_KEY))

  it('double-Shift does NOT open the palette when shortcuts are disabled', () => {
    localStorage.setItem(QUICK_SEARCH_SHORTCUT_KEY, JSON.stringify({ mode: 'double-shift' }))
    localStorage.setItem(SHORTCUTS_ENABLED_KEY, '0')
    const { result } = renderHook(() => useCommandPalette())
    act(() => {
      fireEvent.keyDown(window, { key: 'Shift' })
      fireEvent.keyDown(window, { key: 'Shift' })
    })
    expect(result.current.open).toBe(false)
  })

  it('⌘K does NOT open the palette when shortcuts are disabled', () => {
    localStorage.setItem(SHORTCUTS_ENABLED_KEY, '0')
    const { result } = renderHook(() => useCommandPalette())
    act(() => {
      fireEvent.keyDown(window, { key: 'k', metaKey: true })
    })
    expect(result.current.open).toBe(false)
  })

  it('the nav button (openPalette) still works while shortcuts are disabled', () => {
    localStorage.setItem(SHORTCUTS_ENABLED_KEY, '0')
    const { result } = renderHook(() => useCommandPalette())
    act(() => result.current.openPalette())
    expect(result.current.open).toBe(true)
  })

  it('re-enabling restores double-Shift (no stale first tap carries over)', () => {
    localStorage.setItem(QUICK_SEARCH_SHORTCUT_KEY, JSON.stringify({ mode: 'double-shift' }))
    localStorage.setItem(SHORTCUTS_ENABLED_KEY, '0')
    const { result } = renderHook(() => useCommandPalette())
    // A Shift arrives while disabled (must not seed a pending first tap)…
    act(() => { fireEvent.keyDown(window, { key: 'Shift' }) })
    // …then shortcuts are re-enabled and a single Shift lands.
    localStorage.setItem(SHORTCUTS_ENABLED_KEY, '1')
    act(() => { fireEvent.keyDown(window, { key: 'Shift' }) })
    expect(result.current.open).toBe(false)
    // A genuine double-tap after re-enabling opens as normal.
    act(() => {
      fireEvent.keyDown(window, { key: 'Shift' })
      fireEvent.keyDown(window, { key: 'Shift' })
    })
    expect(result.current.open).toBe(true)
  })
})

describe('useCommandPalette — configurable activation', () => {
  // jsdom localStorage is shared across the file; clear the preference so a
  // mode set here can't leak into later suites, and vice versa.
  afterEach(() => {
    localStorage.removeItem(QUICK_SEARCH_SHORTCUT_KEY)
    localStorage.removeItem(SHORTCUTS_ENABLED_KEY)
  })

  it('default (unconfigured) does NOT open on double-Shift but ⌘K works', () => {
    // Fresh install: default is mod-k, so double-Shift is inactive.
    const a = renderHook(() => useCommandPalette())
    act(() => {
      fireEvent.keyDown(window, { key: 'Shift' })
      fireEvent.keyDown(window, { key: 'Shift' })
    })
    expect(a.result.current.open).toBe(false)
    a.unmount()

    const b = renderHook(() => useCommandPalette())
    act(() => { fireEvent.keyDown(window, { key: 'k', metaKey: true }) })
    expect(b.result.current.open).toBe(true)
  })

  it('explicit double-shift opt-in preserves the gesture for existing users', () => {
    // An existing user who selected double-shift in Settings has it stored.
    localStorage.setItem(QUICK_SEARCH_SHORTCUT_KEY, JSON.stringify({ mode: 'double-shift' }))
    const { result } = renderHook(() => useCommandPalette())
    act(() => {
      fireEvent.keyDown(window, { key: 'Shift' })
      fireEvent.keyDown(window, { key: 'Shift' })
    })
    expect(result.current.open).toBe(true)
  })

  it('double-shift mode: Ctrl+K/⌘K does NOT open the palette (issue #20363)', () => {
    // Switching to double-Shift is how users reclaim Ctrl+K (the terminal
    // "clear to end of line" and many inputs' own binding). The alias must not
    // keep firing, or the setting is useless — the reported bug. Ctrl+K and ⌘K
    // both fall through to the focused input.
    localStorage.setItem(QUICK_SEARCH_SHORTCUT_KEY, JSON.stringify({ mode: 'double-shift' }))
    const { result } = renderHook(() => useCommandPalette())
    act(() => { fireEvent.keyDown(window, { key: 'k', ctrlKey: true }) })
    expect(result.current.open).toBe(false)
    act(() => { fireEvent.keyDown(window, { key: 'k', metaKey: true }) })
    expect(result.current.open).toBe(false)
    // The chosen double-Shift gesture still works.
    act(() => {
      fireEvent.keyDown(window, { key: 'Shift' })
      fireEvent.keyDown(window, { key: 'Shift' })
    })
    expect(result.current.open).toBe(true)
  })

  it('mod-k mode: ⌘K/Ctrl+K toggles, but double-Shift no longer opens', () => {
    localStorage.setItem(QUICK_SEARCH_SHORTCUT_KEY, JSON.stringify({ mode: 'mod-k' }))
    const { result } = renderHook(() => useCommandPalette())
    act(() => {
      fireEvent.keyDown(window, { key: 'Shift' })
      fireEvent.keyDown(window, { key: 'Shift' })
    })
    expect(result.current.open).toBe(false)
    act(() => { fireEvent.keyDown(window, { key: 'k', ctrlKey: true }) })
    expect(result.current.open).toBe(true)
  })

  it('custom mode: the recorded chord toggles; double-Shift and the ⌘K alias are off', () => {
    // Non-mac test env, so the `mod` chord resolves to Ctrl.
    localStorage.setItem(
      QUICK_SEARCH_SHORTCUT_KEY,
      JSON.stringify({ mode: 'custom', custom: { key: 'p', mod: true } }),
    )
    const { result } = renderHook(() => useCommandPalette())
    act(() => {
      fireEvent.keyDown(window, { key: 'Shift' })
      fireEvent.keyDown(window, { key: 'Shift' })
    })
    expect(result.current.open).toBe(false)
    // The ⌘K/Ctrl+K alias is suppressed once a custom chord is bound.
    act(() => { fireEvent.keyDown(window, { key: 'k', ctrlKey: true }) })
    expect(result.current.open).toBe(false)
    // The custom chord (Ctrl+P here) toggles the palette.
    act(() => { fireEvent.keyDown(window, { key: 'p', code: 'KeyP', ctrlKey: true }) })
    expect(result.current.open).toBe(true)
  })
})

describe('CommandPalette — render', () => {
  it('opens onto the recents quick-switcher (no tab strip) with grouped rows', async () => {
    render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    // Empty query -> recents provider (quick switcher), NOT the All aggregator.
    expect(await screen.findByText('Recent Session')).toBeInTheDocument()
    expect(screen.getByText('Current')).toBeInTheDocument() // group header
    expect(screen.queryByText('All Result')).toBeNull()
    // The visible tab strip is gone — scoping is prefix+Tab / sigil driven.
    expect(screen.queryByRole('tab')).toBeNull()
    expect(screen.getByPlaceholderText('Search for anything')).toBeInTheDocument()
  })

  it('keys the sessions search on the open tab set, so a tab change re-fetches', () => {
    H.storeState.dashboard.slots = [{ key: 'chat-b' }, { key: 'chat-a' }]
    const { rerender } = render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    expect(H.sessionsOpenKeys.at(-1)).toBe('chat-a\u0000chat-b')

    H.storeState.dashboard.slots = [{ key: 'chat-b' }]
    rerender(<CommandPalette open onClose={vi.fn()} />)
    expect(H.sessionsOpenKeys.at(-1)).toBe('chat-b')
  })

  it('refreshes recents when a running slot starts a real tool call', async () => {
    H.storeState.dashboard.slots = [
      { key: 'chat-1', title: 'Live session', running: true, messages: 2 },
    ]
    const { rerender } = render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')
    expect(H.recentsProvider.search).toHaveBeenCalledTimes(1)

    H.storeState.chat.slotStatusDetail = {
      'chat-1': { kind: 'tool', purpose: 'Running: read /workspace/src/app.ts', ts: 1 },
    }
    rerender(<CommandPalette open onClose={vi.fn()} />)

    await waitFor(() => expect(H.recentsProvider.search).toHaveBeenCalledTimes(2))
  })

  it('refreshes recents when only the status string changes under a stable kind and ts', async () => {
    // The live fingerprint has to read the field each phase actually carries: a
    // tool phase's `purpose`, any other phase's `label`. A refinement that
    // rewrites the purpose (same kind, same tick) must still re-run the search.
    H.storeState.dashboard.slots = [
      { key: 'chat-1', title: 'Live session', running: true, messages: 2 },
    ]
    H.storeState.chat.slotStatusDetail = {
      'chat-1': { kind: 'tool', purpose: 'Terminal', ts: 1 },
    }
    const { rerender } = render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')
    expect(H.recentsProvider.search).toHaveBeenCalledTimes(1)

    H.storeState.chat.slotStatusDetail = {
      'chat-1': { kind: 'tool', purpose: 'List the temp dir', ts: 1 },
    }
    rerender(<CommandPalette open onClose={vi.fn()} />)
    await waitFor(() => expect(H.recentsProvider.search).toHaveBeenCalledTimes(2))

    H.storeState.chat.slotStatusDetail = {
      'chat-1': { kind: 'thinking', label: 'Compacting…', ts: 1 },
    }
    rerender(<CommandPalette open onClose={vi.fn()} />)
    await waitFor(() => expect(H.recentsProvider.search).toHaveBeenCalledTimes(3))

    H.storeState.chat.slotStatusDetail = {
      'chat-1': { kind: 'thinking', ts: 1 },
    }
    rerender(<CommandPalette open onClose={vi.fn()} />)
    await waitFor(() => expect(H.recentsProvider.search).toHaveBeenCalledTimes(4))
  })

  it('refreshes recents when a running slot starts compacting under an unchanged status detail', async () => {
    // A compaction moves only the slot's run state; the status detail keeps the
    // phase from before it, so the row's "Compacting…" depends on the key reading it.
    H.storeState.dashboard.slots = [
      { key: 'chat-1', title: 'Live session', running: true, messages: 2 },
    ]
    H.storeState.chat.slotStatusDetail = { 'chat-1': { kind: 'thinking', ts: 1 } }
    const { rerender } = render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')
    expect(H.recentsProvider.search).toHaveBeenCalledTimes(1)

    H.storeState.chat.slotRun = { 'chat-1': { state: 'compacting' } }
    rerender(<CommandPalette open onClose={vi.fn()} />)
    await waitFor(() => expect(H.recentsProvider.search).toHaveBeenCalledTimes(2))
  })

  it('refreshes recents when last_ts advances beyond a nonempty activity timestamp', async () => {
    H.storeState.dashboard.slots = [
      {
        key: 'chat-1',
        title: 'Live session',
        running: false,
        messages: 2,
        last_activity_ts: '2026-07-19T10:00:00Z',
        last_ts: '2026-07-21T10:00:00Z',
      },
    ]
    const { rerender } = render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')
    expect(H.recentsProvider.search).toHaveBeenCalledTimes(1)

    H.storeState.dashboard.slots = [
      {
        ...H.storeState.dashboard.slots[0],
        last_ts: '2026-07-22T10:00:00Z',
      },
    ]
    rerender(<CommandPalette open onClose={vi.fn()} />)

    await waitFor(() => expect(H.recentsProvider.search).toHaveBeenCalledTimes(2))
  })

  it('refreshes recents when the simplified-tool-names preference changes', async () => {
    // Rows render the tool status through toolStatusLabel, so the preference is
    // part of the live state the query key covers — otherwise a running row keeps
    // its pre-toggle label until the next status tick or staleTime expiry.
    H.storeState.dashboard.slots = [
      { key: 'chat-1', title: 'Live session', running: true, messages: 2 },
    ]
    H.storeState.chat.slotStatusDetail = {
      'chat-1': { kind: 'tool', purpose: 'Reading the app entrypoint', ts: 1 },
    }
    const { rerender } = render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')
    expect(H.recentsProvider.search).toHaveBeenCalledTimes(1)

    localStorage.setItem('mc-chat-config', JSON.stringify({ simplifiedToolNames: false }))
    await act(async () => {
      window.dispatchEvent(new Event('mc-config-changed'))
      rerender(<CommandPalette open onClose={vi.fn()} />)
    })

    await waitFor(() => expect(H.recentsProvider.search).toHaveBeenCalledTimes(2))
  })

  it('typing a query switches from recents to the All aggregator', async () => {
    render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')
    fireEvent.change(screen.getByRole('textbox', { name: 'Search everywhere' }), { target: { value: 'alice' } })
    // Debounced 150ms before the All search fires.
    expect(await screen.findByText('All Result', {}, { timeout: 2000 })).toBeInTheDocument()
    // The provider switches to All immediately (a transient search('') fires);
    // the typed query lands after the 150ms debounce.
    await waitFor(() => expect(H.allProvider.search).toHaveBeenCalledWith('alice'))
  })

  it('renders nothing when closed', () => {
    render(<CommandPalette open={false} onClose={vi.fn()} />, { wrapper })
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('lets the search input shrink so a narrow row never clips the close button', async () => {
    // The header row is one flex line: search icon · scope chip · input · Tab
    // hint · close button. Everything except the input is shrink-0, and an
    // <input> defaults to `min-width: auto` (~20 characters), so without an
    // explicit min-w-0 the input refuses to yield and the ROW overflows instead.
    // The modal is overflow-hidden, so the overflow is not scrollable — it clips
    // whatever trails the input, losing the close button entirely on a narrow
    // viewport. JSDOM has no layout, so the contract is pinned on the class.
    render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    const input = await screen.findByRole('textbox', { name: 'Search everywhere' })
    expect(input.className).toContain('flex-1')
    expect(input.className).toContain('min-w-0')
  })
})

describe('CommandPalette — keyboard & activation', () => {
  it('prefix + Tab adopts the hinted scope and narrows to that provider', async () => {
    render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')

    // "sess" uniquely prefixes Sessions -> the tab hint appears.
    fireEvent.change(screen.getByRole('textbox', { name: 'Search everywhere' }), { target: { value: 'sess' } })
    expect(await screen.findByText('Sessions')).toBeInTheDocument() // the hint label

    act(() => {
      fireEvent.keyDown(window, { key: 'Tab' })
    })

    // Scope chip adopted: placeholder narrows and the sessions provider serves.
    expect(await screen.findByPlaceholderText('Search sessions…')).toBeInTheDocument()
    expect(await screen.findByText('Session Result')).toBeInTheDocument()
  })

  it('offers NO folders scope — reaching a folder by name belongs to the Command Bar app', async () => {
    render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')

    // "fold" uniquely prefixes nothing here. If a Folders provider is ever put
    // back into this host, the hint label appears and Tab adopts the scope — and
    // this assertion is the thing that says so, because the feature would then
    // have two implementations (this one and `components/commandBar/foldersProvider`)
    // free to disagree about ranking and about what a reveal does.
    fireEvent.change(screen.getByRole('textbox', { name: 'Search everywhere' }), { target: { value: 'fold' } })
    await waitFor(() => expect(H.allProvider.search).toHaveBeenCalled())
    expect(screen.queryByText('Folders')).toBeNull()

    act(() => {
      fireEvent.keyDown(window, { key: 'Tab' })
    })

    // No scope was adopted: the query still reads as an unscoped search.
    expect(screen.queryByPlaceholderText('Search folders…')).not.toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Search everywhere' })).toHaveValue('fold')
  })

  it('a Tab the IME guard declines does not adopt the scope or clear the query', async () => {
    render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')

    fireEvent.change(screen.getByRole('textbox', { name: 'Search everywhere' }), { target: { value: 'sess' } })
    expect(await screen.findByText('Sessions')).toBeInTheDocument() // the hint label

    // The shared hook's latch declines the key (composition live, or the
    // committing keydown inside the post-composition window): the palette's
    // window-capture branch must bail out before adopting the scope hint and
    // wiping the half-composed query.
    H.navReturn.claimKey.mockClear()
    H.navReturn.claimKey.mockReturnValueOnce(false)
    act(() => {
      fireEvent.keyDown(window, { key: 'Tab' })
    })
    expect(H.navReturn.claimKey).toHaveBeenCalledTimes(1)
    expect(screen.queryByPlaceholderText('Search sessions…')).not.toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Search everywhere' })).toHaveValue('sess')

    // Once the latch clears, the same Tab adopts the scope as before.
    act(() => {
      fireEvent.keyDown(window, { key: 'Tab' })
    })
    expect(await screen.findByPlaceholderText('Search sessions…')).toBeInTheDocument()
  })

  it('an Alt+Enter the IME guard declines does not fire the preview', async () => {
    const onAltActivate = vi.fn()
    H.recentResult.onAltActivate = onAltActivate
    try {
      render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
      await screen.findByText('Recent Session')

      H.navReturn.claimKey.mockReturnValueOnce(false)
      act(() => {
        fireEvent.keyDown(window, { key: 'Enter', altKey: true })
      })
      expect(onAltActivate).not.toHaveBeenCalled()

      // Guard clear: the same chord previews the selected row.
      act(() => {
        fireEvent.keyDown(window, { key: 'Enter', altKey: true })
      })
      expect(onAltActivate).toHaveBeenCalledTimes(1)
    } finally {
      H.recentResult.onAltActivate = undefined
    }
  })

  it('a leading sigil ($) instantly scopes to Skills and strips the sigil', async () => {
    render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')

    fireEvent.change(screen.getByRole('textbox', { name: 'Search everywhere' }), { target: { value: '$sla' } })

    expect(await screen.findByPlaceholderText('Search skills…')).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Search everywhere' })).toHaveValue('sla')
  })

  it('re-runs the Skills search when the provider scope moves to another chat', async () => {
    try {
      const { rerender } = render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
      await screen.findByText('Recent Session')
      fireEvent.change(screen.getByRole('textbox', { name: 'Search everywhere' }), { target: { value: '$' } })
      await screen.findByPlaceholderText('Search skills…')
      await waitFor(() => expect(H.skillsProvider.search).toHaveBeenCalled())
      const before = H.skillsProvider.search.mock.calls.length
      H.skillsProvider.scope = 'scope-test-chat-b'
      rerender(<CommandPalette open onClose={vi.fn()} />)
      await waitFor(() => expect(H.skillsProvider.search.mock.calls.length).toBeGreaterThan(before))
    } finally {
      H.skillsProvider.scope = ''
    }
  })

  it('Backspace on an empty scoped query pops the scope chip', async () => {
    render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')

    fireEvent.change(screen.getByRole('textbox', { name: 'Search everywhere' }), { target: { value: '$' } })
    await screen.findByPlaceholderText('Search skills…')

    act(() => {
      fireEvent.keyDown(window, { key: 'Backspace' })
    })

    expect(await screen.findByPlaceholderText('Search for anything')).toBeInTheDocument()
  })

  it('Enter (hook onChoose) activates the selected result and closes', async () => {
    const onClose = vi.fn()
    render(<CommandPalette open onClose={onClose} />, { wrapper })
    await screen.findByText('Recent Session')

    act(() => {
      H.nav.current?.onChoose?.(0)
    })

    expect(H.onActivateRecent).toHaveBeenCalledTimes(1)
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('wires Escape (hook onClose) and the close button to the onClose prop', async () => {
    const onClose = vi.fn()
    render(<CommandPalette open onClose={onClose} />, { wrapper })
    await screen.findByText('Recent Session')

    // Escape is handled inside useListKeyboardNav — assert the same onClose was
    // threaded into the hook so Escape closes the palette.
    expect(H.nav.current?.onClose).toBe(onClose)

    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('clicking a result row activates it and closes', async () => {
    const onClose = vi.fn()
    render(<CommandPalette open onClose={onClose} />, { wrapper })
    const row = await screen.findByText('Recent Session')

    pressMouse(row)

    expect(H.onActivateRecent).toHaveBeenCalledTimes(1)
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})

/**
 * Per-type Enter matrix — central {@link dispatchEnter} routing (§2).
 *
 * Drives the palette's active (All) tab to render exactly one fixture result
 * carrying a declarative `EnterAction`, then fires the shared hook's
 * `onChoose(0, withModifier)` — the same entry point real Enter (`false`) and
 * ⌘/Ctrl+Enter (`true`) keypresses call — and asserts `dispatchEnter` routes to
 * the correct per-type handler with the correct payload, and that the palette
 * closes (`onClose`) after every dispatch.
 *
 * The composer-insert (`enterInsertOrNewSession`) and new-session
 * (`newSessionWithToken`) APIs are the stable hoisted `usePaletteActions` spies;
 * navigate / open-session / open-knowledge / invoke route through the result's
 * own bound closures (`onActivate` / `onCmdActivate` / `action.run`) which we
 * assert as spies (their payload binding is covered by the provider unit tests).
 */
describe('CommandPalette — per-type Enter matrix (dispatchEnter routing)', () => {
  function fixture(over: Partial<Result>): Result {
    return {
      id: 'x:1',
      providerId: 'all',
      title: 'Fixture',
      icon: null,
      score: 10,
      indices: [],
      onActivate: vi.fn(),
      ...over,
    }
  }

  async function mountWith(result: Result): Promise<{ onClose: ReturnType<typeof vi.fn> }> {
    const onClose = vi.fn()
    // Empty query opens on recents; type a query so the All aggregator serves
    // the single fixture (unscoped typing searches everything).
    H.allProvider.search.mockResolvedValue([result])
    render(<CommandPalette open onClose={onClose} />, { wrapper })
    await screen.findByText('Recent Session')
    fireEvent.change(screen.getByRole('textbox', { name: 'Search everywhere' }), { target: { value: 'fixture' } })
    await screen.findByText(result.title, {}, { timeout: 2000 })
    return { onClose }
  }

  // Fire the shared hook's choose callback (Enter → false, ⌘/Ctrl+Enter → true).
  const choose = (withModifier: boolean) =>
    act(() => {
      H.nav.current?.onChoose?.(0, withModifier)
    })

  // Restore the default All-provider result for any later tests.
  afterEach(() => {
    H.allProvider.search.mockResolvedValue([H.allResult])
  })

  it('Sessions (open-session): Enter opens/switches to the session and closes', async () => {
    const onActivate = vi.fn()
    const { onClose } = await mountWith(
      fixture({
        title: 'Session Row',
        providerId: 'sessions',
        enter: { kind: 'open-session', sessionKey: 's-1', title: 'Session Row' },
        onActivate,
      }),
    )
    choose(false)
    expect(onActivate).toHaveBeenCalledTimes(1)
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('Sessions (open-session): ⌘Enter opens in split via onCmdActivate', async () => {
    const onActivate = vi.fn()
    const onCmdActivate = vi.fn()
    const { onClose } = await mountWith(
      fixture({
        title: 'Session Row',
        providerId: 'sessions',
        enter: { kind: 'open-session', sessionKey: 's-1', title: 'Session Row' },
        onActivate,
        onCmdActivate,
      }),
    )
    choose(true)
    expect(onCmdActivate).toHaveBeenCalledTimes(1)
    expect(onActivate).not.toHaveBeenCalled()
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('Skills: Enter navigates to the skills catalog (palette-as-nav) and closes', async () => {
    // Skills rows are a NAVIGATION target — Enter opens /capabilities to
    // view/edit the skill rather than inserting a $token (there is no
    // per-skill deep link yet).
    const { onClose } = await mountWith(
      fixture({
        title: 'Skill Row',
        providerId: 'skills',
        enter: { kind: 'insert-token', token: '$brazil', tokenKind: 'skill' },
      }),
    )
    choose(false)
    expect(H.navigate).toHaveBeenCalledWith('/capabilities')
    expect(H.enterInsertOrNewSession).not.toHaveBeenCalled()
    expect(H.newSessionWithToken).not.toHaveBeenCalled()
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('Skills: ⌘Enter also navigates (no distinct modifier action)', async () => {
    const { onClose } = await mountWith(
      fixture({
        title: 'Skill Row',
        providerId: 'skills',
        enter: { kind: 'insert-token', token: '$brazil', tokenKind: 'skill' },
      }),
    )
    choose(true)
    expect(H.navigate).toHaveBeenCalledWith('/capabilities')
    expect(H.newSessionWithToken).not.toHaveBeenCalled()
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('Prompts (insert-token): Enter inserts the @token into the active composer', async () => {
    const { onClose } = await mountWith(
      fixture({
        title: 'Prompt Row',
        providerId: 'prompts',
        enter: { kind: 'insert-token', token: '@standup', tokenKind: 'prompt' },
      }),
    )
    choose(false)
    expect(H.enterInsertOrNewSession).toHaveBeenCalledWith('@standup')
    expect(H.newSessionWithToken).not.toHaveBeenCalled()
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('Prompts (insert-token): ⌘Enter opens a new session seeded with the @token', async () => {
    const { onClose } = await mountWith(
      fixture({
        title: 'Prompt Row',
        providerId: 'prompts',
        enter: { kind: 'insert-token', token: '@standup', tokenKind: 'prompt' },
      }),
    )
    choose(true)
    expect(H.newSessionWithToken).toHaveBeenCalledWith('@standup')
    expect(H.enterInsertOrNewSession).not.toHaveBeenCalled()
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('Knowledge (open-knowledge): Enter opens/navigates to the entry', async () => {
    const onActivate = vi.fn()
    const onCmdActivate = vi.fn()
    const { onClose } = await mountWith(
      fixture({
        title: 'Knowledge Row',
        providerId: 'knowledge',
        enter: { kind: 'open-knowledge', entryId: 'k1', title: 'Knowledge Row' },
        onActivate,
        onCmdActivate,
      }),
    )
    choose(false)
    expect(onActivate).toHaveBeenCalledTimes(1)
    expect(onCmdActivate).not.toHaveBeenCalled()
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('Knowledge (open-knowledge): ⌘Enter attaches the entry as chat context', async () => {
    const onActivate = vi.fn()
    const onCmdActivate = vi.fn()
    const { onClose } = await mountWith(
      fixture({
        title: 'Knowledge Row',
        providerId: 'knowledge',
        enter: { kind: 'open-knowledge', entryId: 'k1', title: 'Knowledge Row' },
        onActivate,
        onCmdActivate,
      }),
    )
    choose(true)
    expect(onCmdActivate).toHaveBeenCalledTimes(1)
    expect(onActivate).not.toHaveBeenCalled()
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('Knowledge (open-knowledge): ⌘Enter degrades to open when no attach handler is bound', async () => {
    const onActivate = vi.fn()
    const { onClose } = await mountWith(
      fixture({
        title: 'Knowledge Row',
        providerId: 'knowledge',
        enter: { kind: 'open-knowledge', entryId: 'k1', title: 'Knowledge Row' },
        onActivate,
        // no onCmdActivate supplied
      }),
    )
    choose(true)
    expect(onActivate).toHaveBeenCalledTimes(1)
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('Pages (navigate): Enter navigates to the page route', async () => {
    const onActivate = vi.fn()
    const { onClose } = await mountWith(
      fixture({
        title: 'Pages Row',
        providerId: 'pages',
        enter: { kind: 'navigate', route: '/logs' },
        onActivate,
      }),
    )
    choose(false)
    expect(onActivate).toHaveBeenCalledTimes(1)
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('Pages (navigate): ⌘Enter ignores the modifier and still navigates', async () => {
    const onActivate = vi.fn()
    const { onClose } = await mountWith(
      fixture({
        title: 'Pages Row',
        providerId: 'pages',
        enter: { kind: 'navigate', route: '/logs' },
        onActivate,
      }),
    )
    choose(true)
    expect(onActivate).toHaveBeenCalledTimes(1)
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('Actions (invoke): Enter runs the action callback', async () => {
    const run = vi.fn()
    const { onClose } = await mountWith(
      fixture({
        title: 'Action Row',
        providerId: 'actions',
        enter: { kind: 'invoke', run },
        onActivate: vi.fn(),
      }),
    )
    choose(false)
    expect(run).toHaveBeenCalledTimes(1)
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('Actions (invoke): ⌘Enter ignores the modifier and still runs the callback', async () => {
    const run = vi.fn()
    const { onClose } = await mountWith(
      fixture({
        title: 'Action Row',
        providerId: 'actions',
        enter: { kind: 'invoke', run },
        onActivate: vi.fn(),
      }),
    )
    choose(true)
    expect(run).toHaveBeenCalledTimes(1)
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})

/**
 * Scoped-provider error state (issue #1928).
 *
 * A scoped tab whose provider's search REJECTS must render a distinct failure
 * state (message + retry) rather than the ordinary "No matches" empty copy,
 * which would mislabel a backend failure as an empty corpus. The All aggregator
 * is unaffected: it guards each provider and always RESOLVES with a blended
 * list (pinned by allAggregator.test.ts), so isError is never set on the All
 * tab.
 */
describe('CommandPalette — scoped provider error state (issue #1928)', () => {
  // The file-scoped afterEach uses vi.clearAllMocks(), which clears call history
  // but NOT a mockRejectedValue implementation — restore the Sessions provider's
  // default resolve so a rejection set here cannot leak into a later test.
  afterEach(() => {
    H.sessionsProvider.search.mockResolvedValue([H.sessResult])
  })

  it('renders a distinct error state with a Retry (not "No matches") when a scoped provider search rejects', async () => {
    H.sessionsProvider.search.mockRejectedValue(new Error('backend down'))
    render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')

    // Scope to Sessions via prefix + Tab, then the empty-query scoped listing
    // is served by the (now rejecting) Sessions provider.
    fireEvent.change(screen.getByRole('textbox', { name: 'Search everywhere' }), { target: { value: 'sess' } })
    await screen.findByText('Sessions') // scope hint label
    act(() => {
      fireEvent.keyDown(window, { key: 'Tab' })
    })

    expect(await screen.findByText('Search failed')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Retry/ })).toBeInTheDocument()
    // The ordinary empty copy must NOT appear for a failure.
    expect(screen.queryByText('No matches')).toBeNull()
  })

  it('draws a session hit\'s badge as a chip beside its title, and none without one', async () => {
    H.sessionsProvider.search.mockResolvedValue([
      { ...H.sessResult, id: 'sessions:meaning', title: 'Meaning Hit', subtitle: 'the matched passage', badge: 'Related' },
      { ...H.sessResult, id: 'sessions:text', title: 'Text Hit', subtitle: 'the typed words' },
    ])
    render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')
    fireEvent.change(screen.getByRole('textbox', { name: 'Search everywhere' }), { target: { value: 'sess' } })
    await screen.findByText('Sessions')
    act(() => {
      fireEvent.keyDown(window, { key: 'Tab' })
    })
    const meaning = (await screen.findByText('Meaning Hit')).closest('[role="option"]') as HTMLElement
    const text = screen.getByText('Text Hit').closest('[role="option"]') as HTMLElement
    expect(within(meaning).getByTestId('palette-result-badge')).toHaveTextContent('Related')
    expect(within(text).queryByTestId('palette-result-badge')).toBeNull()
  })

  it('re-runs the Sessions search when a tab opens, inside the cache window', async () => {
    H.storeState.dashboard.slots = [{ key: 'chat-a' }]
    const { rerender } = render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')
    fireEvent.change(screen.getByRole('textbox', { name: 'Search everywhere' }), { target: { value: 'sess' } })
    await screen.findByText('Sessions')
    act(() => {
      fireEvent.keyDown(window, { key: 'Tab' })
    })
    await screen.findByText('Session Result')
    const before = H.sessionsProvider.search.mock.calls.length

    // A tab opens; nothing else changes. The ranking reads `open`, so the
    // outer palette query must not serve its cached rows.
    H.storeState.dashboard.slots = [{ key: 'chat-a' }, { key: 'chat-b' }]
    rerender(<CommandPalette open onClose={vi.fn()} />)

    await waitFor(() => expect(H.sessionsProvider.search.mock.calls.length).toBeGreaterThan(before))
  })

  it('the Retry button refetches the scoped provider and shows the results', async () => {
    H.sessionsProvider.search
      .mockRejectedValueOnce(new Error('transient'))
      .mockResolvedValue([H.sessResult])
    render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')

    fireEvent.change(screen.getByRole('textbox', { name: 'Search everywhere' }), { target: { value: 'sess' } })
    await screen.findByText('Sessions')
    act(() => {
      fireEvent.keyDown(window, { key: 'Tab' })
    })

    const retry = await screen.findByRole('button', { name: /Retry/ })
    fireEvent.click(retry)

    // The refetch resolves this time, so the row renders and the error clears.
    expect(await screen.findByText('Session Result')).toBeInTheDocument()
    expect(screen.queryByText('Search failed')).toBeNull()
  })

  it('the All tab shows "No matches" (never the error state) when the aggregator swallows provider failures', async () => {
    // The real All aggregator catches each provider and resolves with []; a
    // fully-swallowed fan-out therefore looks like an empty result, not an
    // error. isError stays false, so the ordinary empty copy shows.
    H.allProvider.search.mockResolvedValue([])
    render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')

    fireEvent.change(screen.getByRole('textbox', { name: 'Search everywhere' }), { target: { value: 'zzz' } })

    expect(await screen.findByText('No matches', {}, { timeout: 2000 })).toBeInTheDocument()
    expect(screen.queryByText('Search failed')).toBeNull()
    expect(screen.queryByRole('button', { name: /Retry/ })).toBeNull()

    H.allProvider.search.mockResolvedValue([H.allResult])
  })
})

/**
 * Sub-threshold "keep typing" empty state (issue #1830).
 *
 * A scoped tab whose provider declares `minQueryChars` must render honest
 * "Type at least N characters…" copy for a non-empty query below the minimum,
 * instead of the generic "No matches" (the provider never searched, so nothing
 * was "matched" against). Ordering ratchet: isError and loading each keep
 * their existing copy, and the All tab (whose client-side scopes can answer a
 * one-character query) never shows the new state.
 */
describe('CommandPalette — sub-threshold min-query empty state (issue #1830)', () => {
  const KEEP_TYPING = 'Type at least 2 characters to search sessions'

  // Restore defaults that clearAllMocks does not reset (implementations).
  afterEach(() => {
    H.sessionsProvider.search.mockResolvedValue([H.sessResult])
    H.allProvider.search.mockResolvedValue([H.allResult])
    H.recentsProvider.search.mockResolvedValue([H.recentResult])
  })

  /** Scope the palette to Sessions (prefix + Tab), then type `q`. */
  async function scopeToSessionsAndType(q: string) {
    render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')
    const input = screen.getByRole('textbox', { name: 'Search everywhere' })
    fireEvent.change(input, { target: { value: 'sess' } })
    await screen.findByText('Sessions') // scope hint label
    act(() => {
      fireEvent.keyDown(window, { key: 'Tab' })
    })
    fireEvent.change(input, { target: { value: q } })
  }

  it('renders the keep-typing copy (not "No matches") for a one-character Sessions query', async () => {
    // Mirror the real provider: a sub-threshold query resolves to [].
    H.sessionsProvider.search.mockResolvedValue([])
    await scopeToSessionsAndType('k')

    expect(await screen.findByText(KEEP_TYPING, {}, { timeout: 2000 })).toBeInTheDocument()
    expect(screen.queryByText('No matches')).toBeNull()
  })

  it('still renders "No matches" for an at-threshold query that genuinely matches nothing', async () => {
    H.sessionsProvider.search.mockResolvedValue([])
    await scopeToSessionsAndType('zz')

    expect(await screen.findByText('No matches', {}, { timeout: 2000 })).toBeInTheDocument()
    expect(screen.queryByText(KEEP_TYPING)).toBeNull()
  })

  it('a provider failure keeps the error copy even for a sub-threshold query (ordering ratchet)', async () => {
    H.sessionsProvider.search.mockRejectedValue(new Error('backend down'))
    await scopeToSessionsAndType('k')

    expect(await screen.findByText('Search failed', {}, { timeout: 2000 })).toBeInTheDocument()
    expect(screen.queryByText(KEEP_TYPING)).toBeNull()
  })

  it('a scoped provider WITHOUT a declared minimum keeps "No matches" for a one-character query', async () => {
    // Pins the `minQueryChars != null` guard: the pages provider declares no
    // minimum, so a sub-2-char query on its tab is a genuine search whose
    // empty result must say "No matches" — a future "default minimum" would
    // break this. (The All-tab test covers scopeProvider === undefined; this
    // covers a scoped provider with the field absent.)
    render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')
    const input = screen.getByRole('textbox', { name: 'Search everywhere' })
    fireEvent.change(input, { target: { value: 'pag' } })
    await screen.findByText('Pages') // scope hint label
    act(() => {
      fireEvent.keyDown(window, { key: 'Tab' })
    })
    fireEvent.change(input, { target: { value: 'k' } })

    expect(await screen.findByText('No matches', {}, { timeout: 2000 })).toBeInTheDocument()
    expect(screen.queryByText(/Type at least/)).toBeNull()
  })

  it('the All tab never shows the keep-typing state for a one-character query', async () => {
    // Unscoped: the aggregator blends client-side scopes that CAN answer one
    // character. An empty blend is a genuine "No matches", not "keep typing".
    H.allProvider.search.mockResolvedValue([])
    render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')

    fireEvent.change(screen.getByRole('textbox', { name: 'Search everywhere' }), { target: { value: 'k' } })

    expect(await screen.findByText('No matches', {}, { timeout: 2000 })).toBeInTheDocument()
    expect(screen.queryByText(KEEP_TYPING)).toBeNull()
  })
})

/**
 * Dismissing the palette gives focus back to whatever held it when
 * the palette opened (falling back to the chat composer when that element is
 * gone). Choosing a row does NOT restore: the chosen action owns focus.
 */
describe('CommandPalette — focus restore on close', () => {
  function outside(tag: 'button' | 'textarea', attrs: Record<string, string> = {}) {
    const el = document.createElement(tag)
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v)
    document.body.appendChild(el)
    return el
  }
  afterEach(() => {
    document.body.querySelectorAll('[data-test-outside]').forEach(el => el.remove())
  })

  it('refocuses the element that was focused before the palette opened', async () => {
    const prev = outside('button', { 'data-test-outside': '' })
    prev.focus()
    const { rerender } = render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')
    // The palette's input takes focus on the next frame.
    await waitFor(() => expect(document.activeElement).toBe(document.querySelector('input')))

    rerender(<CommandPalette open={false} onClose={vi.fn()} />)

    expect(document.activeElement).toBe(prev)
  })

  it('falls back to the chat composer when the previous element is gone', async () => {
    const composer = outside('textarea', { 'data-test-outside': '', 'data-composer-input': '' })
    const prev = outside('button', { 'data-test-outside': '' })
    prev.focus()
    const { rerender } = render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')
    prev.remove()

    rerender(<CommandPalette open={false} onClose={vi.fn()} />)

    expect(document.activeElement).toBe(composer)
  })

  it('leaves focus alone when nothing was focused before opening', async () => {
    const composer = outside('textarea', { 'data-test-outside': '', 'data-composer-input': '' })
    ;(document.activeElement as HTMLElement | null)?.blur()
    const { rerender } = render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    await screen.findByText('Recent Session')

    rerender(<CommandPalette open={false} onClose={vi.fn()} />)

    expect(document.activeElement).not.toBe(composer)
  })

  it('keeps an outside press from clearing the focus the close gives back', async () => {
    // In a browser the press's default action runs after the close (#33323).
    const onClose = vi.fn()
    render(<CommandPalette open onClose={onClose} />, { wrapper })
    await screen.findByText('Recent Session')
    expect(pressMouse(screen.getByRole('dialog'))).toBe(false)
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('does not restore after a row is chosen (its action owns focus)', async () => {
    const prev = outside('button', { 'data-test-outside': '' })
    prev.focus()
    const onClose = vi.fn()
    const { rerender } = render(<CommandPalette open onClose={onClose} />, { wrapper })
    await screen.findByText('Recent Session')
    await waitFor(() => expect(document.activeElement).toBe(document.querySelector('input')))

    act(() => H.nav.current?.onChoose?.(0, false))
    expect(onClose).toHaveBeenCalledTimes(1)
    rerender(<CommandPalette open={false} onClose={onClose} />)

    expect(document.activeElement).not.toBe(prev)
  })
})

describe('CommandPalette — fallback for a failed overlay chunk', () => {
  it('opens on the keys typed before the chunk failed, and Enter acts on them', async () => {
    // QuickSearchSurface falls back to this palette when the overlay's import rejects.
    // Keys typed while the import was pending must arrive here: opening on an empty
    // query shows the recents list, and Enter would switch to the newest session.
    let release: () => void = () => {}
    failingChunk.state.settled = false
    failingChunk.state.promise = new Promise<void>(r => { release = r })
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      const onClose = vi.fn()
      render(
        <QuickSearchSurface
          owners={{}}
          commandBar
          open
          onClose={onClose}
        />,
        { wrapper },
      )
      const catcher = document.activeElement as HTMLInputElement
      expect(catcher.tagName).toBe('INPUT')
      fireEvent.change(catcher, { target: { value: 'alice' } })
      await act(async () => { release(); await failingChunk.state.promise })

      // Waits across QuickSearchSurface's `lazy(() => import('./commandBar/CommandBarOverlay'))`
      // settling into the thrown chunk and its fallback to this palette.
      const input = await screen.findByRole('textbox', { name: 'Search everywhere' }, { timeout: 5000 })
      expect(input).toHaveValue('alice')
      expect(await screen.findByText('All Result')).toBeInTheDocument()
      expect(H.allProvider.search).toHaveBeenCalledWith('alice')
      expect(screen.queryByText('Recent Session')).toBeNull()

      act(() => H.nav.current?.onChoose?.(0, false))
      expect(H.onActivateAll).toHaveBeenCalledTimes(1)
      expect(H.onActivateRecent).not.toHaveBeenCalled()
      expect(onClose).toHaveBeenCalledTimes(1)
    } finally {
      warn.mockRestore()
      error.mockRestore()
    }
  })
})

describe('CommandPalette — keyboard isolation', () => {
  // The palette is modal, so a key pressed inside it must not reach the page's
  // global shortcuts behind it. Those listen in the bubble phase on `document`
  // (useKeyboardShortcuts, useInstanceShortcuts); the quick-search gesture that
  // toggles the palette listens on `window` (useCommandPalette) and is the one
  // key that still travels.
  const documentListener = vi.fn()
  const windowListener = vi.fn()

  afterEach(() => {
    document.removeEventListener('keydown', documentListener)
    window.removeEventListener('keydown', windowListener)
    documentListener.mockReset()
    windowListener.mockReset()
  })

  function mountPalette() {
    document.addEventListener('keydown', documentListener)
    window.addEventListener('keydown', windowListener)
    render(<CommandPalette open onClose={vi.fn()} />, { wrapper })
    return screen.getByPlaceholderText('Search for anything')
  }

  it.each([
    ['the Settings chord', { key: ',', code: 'Comma', altKey: true }],
    ['a session jump', { key: '1', code: 'Digit1', ctrlKey: true }],
    ['the agent monitor', { key: 'g', code: 'KeyG', ctrlKey: true }],
    ['a plain letter', { key: 'a', code: 'KeyA' }],
  ])('keeps %s from reaching the page behind the palette', (_name, init) => {
    const input = mountPalette()
    fireEvent.keyDown(input, init)
    expect(documentListener).not.toHaveBeenCalled()
    expect(windowListener).not.toHaveBeenCalled()
  })

  it('lets the default quick-search gesture through, so it can close the palette', () => {
    const input = mountPalette()
    fireEvent.keyDown(input, { key: 'k', code: 'KeyK', ctrlKey: true })
    expect(windowListener).toHaveBeenCalledTimes(1)
  })

  it('lets a recorded custom quick-search chord through, and Ctrl+K then stops', () => {
    localStorage.setItem(
      QUICK_SEARCH_SHORTCUT_KEY,
      JSON.stringify({ mode: 'custom', custom: { key: 'j', ctrl: true } }),
    )
    const input = mountPalette()
    fireEvent.keyDown(input, { key: 'j', code: 'KeyJ', ctrlKey: true })
    expect(windowListener).toHaveBeenCalledTimes(1)
    fireEvent.keyDown(input, { key: 'k', code: 'KeyK', ctrlKey: true })
    expect(windowListener).toHaveBeenCalledTimes(1)
  })
})
