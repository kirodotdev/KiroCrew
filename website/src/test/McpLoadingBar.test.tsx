import { describe, it, expect, afterEach, vi } from 'vitest'
import { render, screen, act, fireEvent } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import McpLoadingBar, { MCP_RING_FINISH_MS } from '../pages/chat/McpLoadingBar'
import { mcpRingGradient } from '../pages/chat/mcpRingPaint'
import dashboardReducer, { sseMcpReportUpdate } from '../store/dashboardSlice'
import { mcpSessionLoading } from '../lib/mcpSessionReport'
import type { ChatSlot, McpSessionReport } from '../types'
import { i18next } from '../i18n/all'
import { SESSION_DOT_CLASS } from '../pages/chat/McpToolsPanel'
import { COMPOSER_EXPAND_EVENT } from '../pages/chat/composerFocus'

// The system "reduce motion" setting, as Framer Motion reads it.
const motionPref = vi.hoisted(() => ({ reduced: false }))
vi.mock('framer-motion', async orig => ({
  ...(await orig<typeof import('framer-motion')>()),
  useReducedMotion: () => motionPref.reduced,
}))

// A touch device (coarse pointer), as `isTouchDevice` reads it.
const touchPref = vi.hoisted(() => ({ touch: false }))
vi.mock('../utils/isTouchDevice', () => ({ isTouchDevice: () => touchPref.touch }))

const report = (over: Partial<McpSessionReport> = {}): McpSessionReport => ({
  configured: [],
  ready: [],
  failed: [],
  awaiting_auth: [],
  failures: {},
  ...over,
})

const slot = (key: string, mcp_report: McpSessionReport | null): ChatSlot =>
  ({ key, messages: 0, running: false, mcp_report }) as ChatSlot

function renderBar(slots: ChatSlot[], activeKey: string | null = 'slot-1') {
  const store = configureStore({
    reducer: { dashboard: dashboardReducer },
    preloadedState: { dashboard: { slots } } as never,
  })
  const view = (key: string | null) => (
    <Provider store={store}>
      <McpLoadingBar slot={key} />
    </Provider>
  )
  const utils = render(view(activeKey))
  const update = (mcp_report: McpSessionReport | null) =>
    act(() => { store.dispatch(sseMcpReportUpdate({ slot: 'slot-1', mcp_report })) })
  return { store, update, show: (key: string | null) => utils.rerender(view(key)), ...utils }
}

const pill = () => screen.queryByTestId('mcp-loading-pill')
const count = () => screen.getByTestId('mcp-loading-count').textContent
// [lit, total]: the ring's arcs, read off the element that draws them.
const segments = () => {
  const ring = screen.getByTestId('mcp-ring')
  return [Number(ring.dataset.ready), Number(ring.dataset.total)]
}
const finishing = () => screen.getByTestId('mcp-loading-bar').dataset.finishing

afterEach(async () => {
  vi.useRealTimers()
  await act(async () => { await i18next.changeLanguage('en') })
})

describe('McpLoadingBar: when it shows', () => {
  it('renders nothing when no slot is active', () => {
    renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))], null)
    expect(pill()).toBeNull()
  })

  it('renders nothing when the session has published no report', () => {
    renderBar([slot('slot-1', null)])
    expect(pill()).toBeNull()
  })

  it('renders nothing for a report that does not say which servers are connecting', () => {
    // A gateway or an agent backend that sends no `states`: a configured server
    // nobody has heard from is unreported, and that is not shown as loading.
    renderBar([slot('slot-1', report({ configured: ['a', 'b'], ready: ['a'] }))])
    expect(pill()).toBeNull()
  })

  it('renders nothing for a chat it never saw loading', () => {
    renderBar([slot('slot-1', report({ ready: ['a', 'b'], states: {} }))])
    expect(pill()).toBeNull()
  })

  it('renders nothing when the only servers not ready are not loading', () => {
    renderBar([slot('slot-1', report({
      ready: ['a'],
      states: { failed: ['b'], needs_sign_in: ['c'], disabled: ['d'], registry_dropped: ['e'] },
    }))])
    expect(pill()).toBeNull()
  })
})

describe('McpLoadingBar: the ring and the count', () => {
  it('draws one segment per loading server, the ready ones lit first', () => {
    renderBar([slot('slot-1', report({ ready: ['a', 'b'], states: { connecting: ['c', 'd', 'e'] } }))])
    expect(segments()).toEqual([2, 5])
    expect(count()).toBe('2 / 5 MCP')
    // The name starts with the visible text (WCAG 2.5.3), then the full sentence.
    expect(pill()).toHaveAccessibleName('2 / 5 MCP, 2 of 5 MCP servers ready')
    expect(pill()!.getAttribute('aria-label')!.startsWith(count()!)).toBe(true)
  })

  it('leaves failed, sign-in, switched-off and left-out servers out of the ring and both numbers', () => {
    renderBar([slot('slot-1', report({
      ready: ['a'],
      states: { connecting: ['b'], failed: ['c'], needs_sign_in: ['d'], disabled: ['e'], registry_dropped: ['f'] },
      states_omitted: 3,
    }))])
    expect(segments()).toEqual([1, 2])
    expect(count()).toBe('1 / 2 MCP')
  })

  it('lights a segment as each server connects', () => {
    const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b', 'c'] } }))])
    expect(segments()).toEqual([1, 3])
    update(report({ ready: ['a', 'b'], states: { connecting: ['c'] } }))
    expect(segments()).toEqual([2, 3])
    expect(count()).toBe('2 / 3 MCP')
  })

  it('shows full when the last server connects, then goes away by itself', () => {
    vi.useFakeTimers()
    const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b', 'c'] } }))])
    update(report({ ready: ['a', 'b', 'c'], states: {} }))
    expect(segments()).toEqual([3, 3])
    expect(count()).toBe('3 / 3 MCP')
    expect(finishing()).toBe('true')
    act(() => { vi.advanceTimersByTime(MCP_RING_FINISH_MS) })
    expect(pill()).toBeNull()
  })

  it('goes away at once, with no full ring, when a server it waited for fails', () => {
    const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))])
    update(report({ ready: ['a'], failed: ['b'], states: { failed: ['b'] } }))
    expect(pill()).toBeNull()
  })

  it('shows no full ring when one awaited server failed while another kept connecting', () => {
    const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b', 'c'] } }))])
    update(report({ ready: ['a'], failed: ['b'], states: { connecting: ['c'], failed: ['b'] } }))
    expect(count()).toBe('1 / 2 MCP')
    update(report({ ready: ['a', 'c'], failed: ['b'], states: { failed: ['b'] } }))
    expect(pill()).toBeNull()
  })

  it('draws one arc per server from the top, the ready ones lit', () => {
    expect(mcpRingGradient(1, 1)).toBe('conic-gradient(var(--ok) 0deg 360deg, transparent 360deg 360deg)')
    const two = mcpRingGradient(1, 2)
    expect(two.match(/var\(--ok\)/g)).toHaveLength(1)
    expect(two.match(/var\(--muted\)/g)).toHaveLength(1)
    expect(two).toMatch(/^conic-gradient\(var\(--ok\) 0deg 165deg, transparent 165deg 180deg, /)
  })

  it('goes away at once when every server it waited for fails', () => {
    const { update } = renderBar([slot('slot-1', report({ states: { connecting: ['b'] } }))])
    update(report({ failed: ['b'], states: { failed: ['b'] } }))
    expect(pill()).toBeNull()
  })

  it('goes away at once when the session is reset and its report is cleared', () => {
    const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))])
    update(null)
    expect(pill()).toBeNull()
  })

  it('shows again, from its own count, when a finished chat starts a server again', () => {
    vi.useFakeTimers()
    const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))])
    update(report({ ready: ['a', 'b'], states: {} }))
    update(report({ ready: ['a'], states: { connecting: ['b'] } }))
    expect(finishing()).toBe('false')
    expect(count()).toBe('1 / 2 MCP')
    act(() => { vi.advanceTimersByTime(MCP_RING_FINISH_MS) })
    expect(count()).toBe('1 / 2 MCP')
  })

  it('renders the count as one catalog value', async () => {
    // en-XA brackets every catalog value, so a count glued from fragments would not be one bracketed run.
    await act(async () => { await i18next.changeLanguage('en-XA') })
    renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b', 'c'] } }))])
    expect(count()).toMatch(/^\[1 [^[\]]* 3 [^[\]]*\]$/)
  })

  it('formats the numbers in the app language', async () => {
    await act(async () => { await i18next.changeLanguage('bn') })
    renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b', 'c'] } }))])
    expect(count()).toContain('১')
    expect(count()).toContain('৩')
    expect(count()).not.toMatch(/[0-9]/)
  })
})

describe('McpLoadingBar: the list', () => {
  const mixed = report({
    ready: ['up'],
    states: { connecting: ['slow', 'slower'], failed: ['broken'], disabled: ['off'] },
  })
  const rows = () => screen.getAllByTestId('mcp-loading-row').map(r => r.textContent)

  it('is closed until asked for, and opens from the keyboard', async () => {
    const user = userEvent.setup()
    renderBar([slot('slot-1', mixed)])
    expect(pill()).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByTestId('mcp-loading-list')).toBeNull()
    await user.tab()
    expect(pill()).toHaveFocus()
    await user.keyboard('{Enter}')
    expect(pill()).toHaveAttribute('aria-expanded', 'true')
    const controlled = document.getElementById(pill()!.getAttribute('aria-controls')!)
    expect(controlled).toContainElement(screen.getByTestId('mcp-loading-list'))
  })

  it('lists only the servers still connecting', async () => {
    const user = userEvent.setup()
    const { update } = renderBar([slot('slot-1', mixed)])
    await user.click(pill()!)
    expect(rows()).toEqual(['slow', 'slower'])
    update(report({ ready: ['up', 'slow'], states: { connecting: ['slower'], failed: ['broken'] } }))
    expect(rows()).toEqual(['slower'])
  })

  it('labels the rows with how many are connecting, then how many just connected', async () => {
    const user = userEvent.setup()
    const { update } = renderBar([slot('slot-1', mixed)])
    await user.click(pill()!)
    const label = () => screen.getByTestId('mcp-loading-list-label').textContent
    expect(label()).toBe('2 connecting')
    update(report({ ready: ['up', 'slow'], states: { connecting: ['slower'] } }))
    expect(label()).toBe('1 connecting')
    update(report({ ready: ['up', 'slow', 'slower'], states: {} }))
    expect(label()).toBe('1 just connected')
  })

  it('stays open through the finish, its rows lit, then goes away as one piece', async () => {
    const user = userEvent.setup()
    const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))])
    await user.click(pill()!)
    vi.useFakeTimers()
    update(report({ ready: ['a', 'b'], states: {} }))
    expect(rows()).toEqual(['b'])
    // Each row lights as its server is ready.
    const dot = screen.getByTestId('mcp-loading-row').querySelector('span')!
    expect(dot.className).toContain(SESSION_DOT_CLASS.started)
    expect(pill()).toHaveAttribute('aria-expanded', 'true')
    expect(pill()).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByTestId('mcp-loading-motion').dataset.leaving).toBe('true')
    act(() => { vi.advanceTimersByTime(MCP_RING_FINISH_MS) })
    expect(pill()).toBeNull()
    // The next loading in this slot starts closed.
    update(report({ ready: ['a', 'b'], states: { connecting: ['c'] } }))
    expect(pill()).toHaveAttribute('aria-expanded', 'false')
  })

  it('keeps the last rows through the finish, without bringing back servers that connected earlier', async () => {
    const user = userEvent.setup()
    const { update } = renderBar([slot('slot-1', report({ states: { connecting: ['b', 'c'] } }))])
    await user.click(pill()!)
    update(report({ ready: ['b'], states: { connecting: ['c'] } }))
    expect(rows()).toEqual(['c'])
    update(report({ ready: ['b', 'c'], states: {} }))
    expect(rows()).toEqual(['c'])
    expect(count()).toBe('2 / 2 MCP')
  })

  it('hands focus to the composer when the pill goes while it has focus', () => {
    vi.useFakeTimers()
    const composer = document.createElement('textarea')
    composer.setAttribute('data-composer-input', '')
    document.body.appendChild(composer)
    try {
      const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))])
      act(() => { pill()!.focus() })
      update(report({ ready: ['a', 'b'], states: {} }))
      act(() => { vi.advanceTimersByTime(MCP_RING_FINISH_MS) })
      expect(pill()).toBeNull()
      expect(composer).toHaveFocus()
    } finally {
      composer.remove()
    }
  })

  it.each([
    ['a server it waited for fails', report({ ready: ['a'], failed: ['b'], states: { failed: ['b'] } })],
    ['the session is reset', null],
  ])('hands focus to the composer when the pill goes at once because %s', (_why, next) => {
    const composer = document.createElement('textarea')
    composer.setAttribute('data-composer-input', '')
    document.body.appendChild(composer)
    try {
      const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))])
      act(() => { pill()!.focus() })
      update(next)
      expect(pill()).toBeNull()
      expect(composer).toHaveFocus()
    } finally {
      composer.remove()
    }
  })

  it.each([
    ['every server connects', report({ ready: ['a', 'b'], states: {} })],
    ['a server it waited for fails', report({ ready: ['a'], failed: ['b'], states: { failed: ['b'] } })],
    ['the session is reset', null],
  ])('hands focus to the collapsed composer bar, not the page, when %s', (_why, next) => {
    vi.useFakeTimers()
    // A collapsed composer mounts no input, only its expand button. The side
    // chat's bar comes first in the document and must be skipped.
    const sideChat = document.createElement('div')
    sideChat.setAttribute('data-side-chat-input', '')
    const sideBar = document.createElement('button')
    sideBar.setAttribute('data-testid', 'composer-collapsed-bar')
    sideChat.appendChild(sideBar)
    const bar = document.createElement('button')
    bar.setAttribute('data-testid', 'composer-collapsed-bar')
    const expandBar = vi.fn()
    bar.addEventListener('click', expandBar)
    const expandRequest = vi.fn()
    window.addEventListener(COMPOSER_EXPAND_EVENT, expandRequest)
    document.body.append(sideChat, bar)
    try {
      const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))])
      act(() => { pill()!.focus() })
      update(next)
      act(() => { vi.advanceTimersByTime(MCP_RING_FINISH_MS) })
      expect(pill()).toBeNull()
      expect(bar).toHaveFocus()
      // Focus only: nothing asks the composer to expand.
      expect(expandBar).not.toHaveBeenCalled()
      expect(expandRequest).not.toHaveBeenCalled()
    } finally {
      window.removeEventListener(COMPOSER_EXPAND_EVENT, expandRequest)
      sideChat.remove()
      bar.remove()
    }
  })

  it('skips a message that carries the composer markers and focuses the real collapsed bar', () => {
    // Rendered markdown keeps data attributes, so a message can carry both
    // markers ahead of the app's own bar. Both spoofs are focusable here, so a
    // lookup that trusted them would visibly land on one.
    const message = document.createElement('div')
    message.setAttribute('data-guide-untrusted', '')
    const fakeInput = document.createElement('div')
    fakeInput.setAttribute('data-composer-input', '')
    fakeInput.tabIndex = 0
    const fakeBar = document.createElement('button')
    fakeBar.setAttribute('data-testid', 'composer-collapsed-bar')
    message.append(fakeInput, fakeBar)
    const bar = document.createElement('button')
    bar.setAttribute('data-testid', 'composer-collapsed-bar')
    document.body.append(message, bar)
    try {
      const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))])
      act(() => { pill()!.focus() })
      update(null)
      expect(pill()).toBeNull()
      expect(bar).toHaveFocus()
    } finally {
      message.remove()
      bar.remove()
    }
  })

  it('on a touch device with a keyboard, focuses the collapsed bar but never the composer input', () => {
    touchPref.touch = true
    const bar = document.createElement('button')
    bar.setAttribute('data-testid', 'composer-collapsed-bar')
    document.body.appendChild(bar)
    try {
      // Collapsed: the expand button is not editable, so it takes focus.
      const first = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))])
      act(() => { pill()!.focus() })
      first.update(null)
      expect(pill()).toBeNull()
      expect(bar).toHaveFocus()
      first.unmount()
      bar.remove()
      // Expanded: focusing the input would open the on-screen keyboard.
      const composer = document.createElement('textarea')
      composer.setAttribute('data-composer-input', '')
      document.body.appendChild(composer)
      try {
        const second = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))])
        act(() => { pill()!.focus() })
        second.update(null)
        expect(pill()).toBeNull()
        expect(composer).not.toHaveFocus()
      } finally {
        composer.remove()
      }
    } finally {
      touchPref.touch = false
      bar.remove()
    }
  })

  it('leaves focus alone when it is not in the pill', () => {
    vi.useFakeTimers()
    const composer = document.createElement('textarea')
    composer.setAttribute('data-composer-input', '')
    const other = document.createElement('button')
    document.body.append(composer, other)
    try {
      const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))])
      other.focus()
      update(report({ ready: ['a', 'b'], states: {} }))
      act(() => { vi.advanceTimersByTime(MCP_RING_FINISH_MS) })
      expect(other).toHaveFocus()
    } finally {
      composer.remove()
      other.remove()
    }
  })

  it('fades its bottom edge only while rows sit below the fold', async () => {
    // jsdom lays nothing out, so the scroller's metrics are set by hand and a
    // scroll event asks for the same re-measure a real scroll does.
    const user = userEvent.setup()
    renderBar([slot('slot-1', mixed)])
    await user.click(pill()!)
    const scroller = screen.getByTestId('mcp-loading-scroller')
    expect(scroller.className).not.toContain('mask-image')
    const metrics = { scrollHeight: 500, clientHeight: 256, scrollTop: 0 }
    for (const key of ['scrollHeight', 'clientHeight', 'scrollTop'] as const) {
      Object.defineProperty(scroller, key, { configurable: true, get: () => metrics[key] })
    }
    fireEvent.scroll(scroller)
    expect(scroller.className).toContain('mask-image')
    metrics.scrollTop = 244 // scrolled to the end: nothing is left below
    fireEvent.scroll(scroller)
    expect(scroller.className).not.toContain('mask-image')
  })

  it.each([
    ['a reset clears the report', null],
    ['every server it waited for fails', report({ failed: ['b'], states: { failed: ['b'] } })],
  ])('starts closed for the next session in the slot after %s', async (_why, between) => {
    const user = userEvent.setup()
    const { update } = renderBar([slot('slot-1', report({ states: { connecting: ['b'] } }))])
    await user.click(pill()!)
    expect(pill()).toHaveAttribute('aria-expanded', 'true')
    update(between)
    expect(pill()).toBeNull()
    update(report({ states: { connecting: ['c'] } }))
    expect(pill()).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByTestId('mcp-loading-list')).toBeNull()
  })

  it('starts closed in another session', async () => {
    const user = userEvent.setup()
    const { show } = renderBar([
      slot('slot-1', report({ states: { connecting: ['b'] } })),
      slot('slot-2', report({ states: { connecting: ['c'] } })),
    ])
    await user.click(pill()!)
    show('slot-2')
    expect(pill()).toHaveAttribute('aria-expanded', 'false')
  })

  it('never shows another session\'s list under this pill', async () => {
    const user = userEvent.setup()
    const { show } = renderBar([
      slot('slot-1', report({ states: { connecting: ['b'] } })),
      slot('slot-2', report({ states: { connecting: ['c'] } })),
    ])
    await user.click(pill()!)
    expect(rows()).toEqual(['b'])
    show('slot-2')
    expect(screen.queryByTestId('mcp-loading-list')).toBeNull()
  })

  it('does not carry a finishing ring into another session', () => {
    vi.useFakeTimers()
    const { update, show } = renderBar([
      slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } })),
      slot('slot-2', report({ ready: ['x'], states: {} })),
    ])
    update(report({ ready: ['a', 'b'], states: {} }))
    show('slot-2')
    expect(pill()).toBeNull()
    // Back in the first session the finish is over: no ring is left stuck on screen.
    show('slot-1')
    act(() => { vi.advanceTimersByTime(MCP_RING_FINISH_MS) })
    expect(pill()).toBeNull()
  })

  it('still goes away on time when another report frame arrives during the finish', () => {
    vi.useFakeTimers()
    const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))])
    update(report({ ready: ['a', 'b'], states: {} }))
    act(() => { vi.advanceTimersByTime(MCP_RING_FINISH_MS / 2) })
    update(report({ ready: ['a'], failed: ['b'], states: { failed: ['b'] } }))
    expect(finishing()).toBe('true')
    // The frame did not restart the timer: it ends at the first finish's time.
    act(() => { vi.advanceTimersByTime(MCP_RING_FINISH_MS / 2) })
    expect(pill()).toBeNull()
  })

  it('goes away at once when the session is reset during the finish', () => {
    vi.useFakeTimers()
    const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))])
    update(report({ ready: ['a', 'b'], states: {} }))
    expect(pill()).not.toBeNull()
    update(null)
    expect(pill()).toBeNull()
  })

  it('keeps the same button, and its focus, from loading into the finish', () => {
    vi.useFakeTimers()
    const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))])
    const before = pill()!
    before.focus()
    update(report({ ready: ['a', 'b'], states: {} }))
    expect(pill()).toBe(before)
    expect(before).toHaveFocus()
  })
})

describe('McpLoadingBar: motion and announcements', () => {
  it('shrinks away when its wait is over', () => {
    vi.useFakeTimers()
    const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))])
    expect(screen.getByTestId('mcp-loading-motion').dataset.leaving).toBe('false')
    update(report({ ready: ['a', 'b'], states: {} }))
    expect(screen.getByTestId('mcp-loading-motion').dataset.leaving).toBe('true')
  })

  it('leaves without motion when motion is reduced', () => {
    vi.useFakeTimers()
    motionPref.reduced = true
    try {
      const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b'] } }))])
      update(report({ ready: ['a', 'b'], states: {} }))
      expect(finishing()).toBe('true')
      expect(screen.getByTestId('mcp-loading-motion').dataset.leaving).toBe('false')
      act(() => { vi.advanceTimersByTime(MCP_RING_FINISH_MS) })
      expect(pill()).toBeNull()
    } finally {
      motionPref.reduced = false
    }
  })

  it('says once, in a status region, that servers are still connecting, and drops it after', () => {
    vi.useFakeTimers()
    const { update } = renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b', 'c'] } }))])
    const status = screen.getByRole('status')
    expect(status).toHaveTextContent('MCP servers are still connecting.')
    expect(status.textContent).not.toMatch(/[0-9]/)
    update(report({ ready: ['a', 'b'], states: { connecting: ['c'] } }))
    expect(screen.getByRole('status')).toBe(status)
    update(report({ ready: ['a', 'b', 'c'], states: {} }))
    expect(screen.queryByTestId('mcp-loading-status')).toBeNull()
  })

  it('keeps the count out of every live region, so each connect is not read out', () => {
    renderBar([slot('slot-1', report({ ready: ['a'], states: { connecting: ['b', 'c'] } }))])
    expect(pill()!.closest('[role="status"], [aria-live]')).toBeNull()
    expect(screen.getByTestId('mcp-ring')).toHaveAttribute('aria-hidden', 'true')
  })
})

describe('mcpSessionLoading', () => {
  it('reads nothing as connecting from a report without states', () => {
    expect(mcpSessionLoading(null).connecting).toEqual([])
    expect(mcpSessionLoading(report({ configured: ['a'], ready: [] })).connecting).toEqual([])
  })

  it('puts a server in one row only, the not-ready state winning over ready', () => {
    // A server that reconnects is in `connecting` again; a stale `ready` entry
    // for it must not count it twice.
    const got = mcpSessionLoading(report({ ready: ['a', 'b'], states: { connecting: ['b', 'b'], failed: ['b', 'c'] } }))
    expect(got.connecting).toEqual(['b'])
    expect(got.ready).toEqual(['a'])
    expect(got).toEqual({ connecting: ['b'], ready: ['a'] })
  })

  it('ignores wire data that is not a list of names', () => {
    const bad = { connecting: 'slow', failed: [7, null, '', 'x'] } as unknown as McpSessionReport['states']
    const got = mcpSessionLoading(report({ states: bad, states_omitted: -3 }))
    expect(got).toEqual({ connecting: [], ready: [] })
  })
})

describe('list label plurals', () => {
  afterEach(async () => { await i18next.changeLanguage('en') })

  it('agrees with the number, so one server left does not read as plural', async () => {
    await i18next.changeLanguage('de')
    const label = (count: number) => i18next.t('pages.chat.mcpLoadingBar.connecting_count', { count, n: String(count) })
    expect(label(1)).toBe('1 verbindet sich')
    expect(label(2)).toBe('2 verbinden sich')
    await i18next.changeLanguage('es')
    const done = (count: number) => i18next.t('pages.chat.mcpLoadingBar.connected_count', { count, n: String(count) })
    expect(done(1)).toBe('1 recién conectado')
    expect(done(3)).toBe('3 recién conectados')
  })
})
