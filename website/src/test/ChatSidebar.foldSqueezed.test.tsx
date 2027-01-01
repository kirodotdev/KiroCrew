/**
 * Beside a right dock the fold list can be left narrower than it is usable
 * (SIDEBAR_MIN). It stays open, but is inert and hidden from assistive tech,
 * so its clipped New and menu controls take no focus, by keyboard or pointer,
 * and focus inside it is not stranded. It returns when the dock leaves.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { openBottomTerminal, closeBottomTerminal, releaseRightDockExit, setTerminalPosition, setBottomTerminalWidth, __resetBottomTerminal } from '../hooks/useBottomTerminal'
import { setTerminalEnabledFlag } from '../utils/terminalRegistry'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'

const segmentsMock = vi.hoisted(() => ({ value: null as null | { x: number; width: number }[] }))
vi.mock('../hooks/useViewportSegments', async (orig) => ({
  ...(await orig<typeof import('../hooks/useViewportSegments')>()),
  useViewportSegments: () => segmentsMock.value,
}))

// Render framer-motion elements as plain DOM (jsdom can't run projection).
vi.mock('framer-motion', async () => {
  const React = await import('react')
  const FRAMER_PROPS = new Set([
    'layout', 'layoutId', 'layoutScroll', 'initial', 'animate', 'exit',
    'transition', 'variants', 'whileHover', 'whileTap', 'whileInView',
    'drag', 'dragConstraints', 'dragElastic', 'onAnimationComplete',
  ])
  const make = (tag: string) =>
    React.forwardRef((props: Record<string, unknown> & { children?: unknown }, ref: unknown) => {
      // Framer copies `layout`/`layoutId` into the projection node at mount and
      // never re-reads them, so what an element mounted with is what it keeps.
      const atMount = React.useRef({ layout: props.layout, layoutId: props.layoutId, layoutScroll: props.layoutScroll, initial: props.initial })
      const clean: Record<string, unknown> = {
        'data-mount-layout': String(atMount.current.layout),
        'data-mount-layout-id': atMount.current.layoutId,
        'data-mount-layout-scroll': String(atMount.current.layoutScroll),
        'data-mount-initial': JSON.stringify(atMount.current.initial),
      }
      for (const k of Object.keys(props)) {
        if (k === 'children') continue
        if (k === 'layoutId') { clean['data-layout-id'] = props[k]; continue }
        if (k === 'layout') { clean['data-layout'] = String(props[k]); continue }
        if (k === 'transition') { clean['data-layout-transition'] = JSON.stringify((props[k] as { layout?: unknown } | undefined)?.layout); continue }
        if (FRAMER_PROPS.has(k)) continue
        clean[k] = props[k]
      }
      return React.createElement(tag, { ...clean, ref: ref as never }, props.children as never)
    })
  // One component per tag, as the real `motion.div` is: a fresh one per access
  // would remount every motion element whenever its parent re-renders.
  const components = new Map<string, ReturnType<typeof make>>()
  const motion = new Proxy({}, {
    get: (_t, tag: string) => {
      if (!components.has(tag)) components.set(tag, make(tag))
      return components.get(tag)
    },
  })
  return {
    motion,
    AnimatePresence: ({ children }: { children?: unknown }) => React.createElement(React.Fragment, null, children as never),
    LayoutGroup: ({ children }: { children?: unknown }) => React.createElement(React.Fragment, null, children as never),
  }
})

vi.mock('../components/ProjectPicker', () => ({ default: () => null }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: false, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({} as Record<string, unknown>, {
    get: () => vi.fn().mockResolvedValue([]),
  }),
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

function renderSidebar(embedded: boolean) {
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots: [], approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as never,
    chat: { activeSlot: null, slotStatusDetail: {} } as never,
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, refetchOnMount: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], [])
  const onWidthChange = vi.fn()
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={[]} activeSlot={null} unreadSlots={[]}
              history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]}
              embedded={embedded} onWidthChange={onWidthChange}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return { onWidthChange }
}

beforeEach(() => {
  localStorage.clear()
  // 867px book pose: 475.5 | 391.5.
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 867 })
  segmentsMock.value = [{ x: 0, width: 475.5 }, { x: 475.5, width: 391.5 }]
})
afterEach(() => {
  act(() => { __resetBottomTerminal(); setTerminalEnabledFlag(false) })
  cleanup(); segmentsMock.value = null; vi.clearAllMocks()
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1024 })
})

const list = () => document.querySelector<HTMLElement>('[data-ui-location="sessions.list"]')!
const openDock = () => act(() => { setTerminalEnabledFlag(true); setTerminalPosition('right'); setBottomTerminalWidth(420); openBottomTerminal() })

describe('the fold list squeezed by a right dock', () => {
  it('is a normal, reachable list with room beside the fold', () => {
    renderSidebar(false)
    expect(list()).not.toHaveAttribute('inert')
    expect(list()).not.toHaveAttribute('aria-hidden')
  })

  it('under its usable width, is inert and aria-hidden, and Tab never lands inside it', async () => {
    renderSidebar(false)
    openDock()
    expect(list()).toHaveAttribute('inert')
    expect(list()).toHaveAttribute('aria-hidden', 'true')
    expect(screen.queryByRole('region', { name: /sessions/i })).toBeNull()
    const user = userEvent.setup()
    for (let i = 0; i < 8; i++) {
      await user.tab()
      expect(list().contains(document.activeElement)).toBe(false)
    }
  })

  it('moves focus out when it is squeezed while focus is inside', () => {
    renderSidebar(false)
    const inside = list().querySelector<HTMLElement>('button, [tabindex="0"], input')!
    inside.focus()
    expect(list().contains(document.activeElement)).toBe(true)
    openDock()
    expect(list().contains(document.activeElement)).toBe(false)
  })

  it('a pointer press on a clipped control does not reach it', async () => {
    renderSidebar(false)
    openDock()
    const control = list().querySelector<HTMLElement>('button')!
    const onClick = vi.fn()
    control.addEventListener('click', onClick)
    // inert makes the subtree unreachable: user-event honours it as pointer-events none.
    expect(list().closest('[inert]')).not.toBeNull()
    await userEvent.setup({ pointerEventsCheck: 0 }).click(control).catch(() => {})
    expect(document.activeElement).not.toBe(control)
  })

  it('returns, reachable again, once the dock has left', () => {
    renderSidebar(false)
    openDock()
    act(() => { closeBottomTerminal(); releaseRightDockExit() })
    expect(list()).not.toHaveAttribute('inert')
    expect(list()).not.toHaveAttribute('aria-hidden')
  })

  it('gives focus back to the list control it took it from once the dock has left', () => {
    renderSidebar(false)
    const inside = list().querySelector<HTMLElement>('button, [tabindex="0"], input')!
    inside.focus()
    openDock()
    expect(document.activeElement).not.toBe(inside)
    act(() => { closeBottomTerminal(); releaseRightDockExit() })
    expect(document.activeElement).toBe(inside)
  })

  it('leaves focus where the person moved it while the list was squeezed', () => {
    renderSidebar(false)
    const outside = document.createElement('button')
    document.body.appendChild(outside)
    const inside = list().querySelector<HTMLElement>('button, [tabindex="0"], input')!
    inside.focus()
    openDock()
    outside.focus()
    act(() => { closeBottomTerminal(); releaseRightDockExit() })
    expect(document.activeElement).toBe(outside)
    outside.remove()
  })

  it('keeps focus in the composer once the person has typed there', () => {
    renderSidebar(false)
    const composer = document.createElement('textarea')
    composer.setAttribute('data-composer-input', '')
    document.body.appendChild(composer)
    const inside = list().querySelector<HTMLElement>('button, [tabindex="0"], input')!
    inside.focus()
    openDock()
    expect(document.activeElement).toBe(composer)
    fireEvent.input(composer, { target: { value: 'typed' } })
    act(() => { closeBottomTerminal(); releaseRightDockExit() })
    expect(document.activeElement).toBe(composer)
    composer.remove()
  })

  it('hands focus to the chat composer with the caret at the end of its draft', () => {
    renderSidebar(false)
    // The rich composer is a contenteditable: a bare focus() leaves the caret at 0.
    const composer = document.createElement('div')
    composer.setAttribute('data-composer-input', '')
    composer.contentEditable = 'true'
    composer.tabIndex = 0
    composer.textContent = 'draft'
    document.body.appendChild(composer)
    const inside = list().querySelector<HTMLElement>('button, [tabindex="0"], input')!
    inside.focus()
    openDock()
    expect(document.activeElement).toBe(composer)
    const sel = window.getSelection()!
    expect(sel.isCollapsed).toBe(true)
    expect(sel.anchorNode === composer ? sel.anchorOffset : -1).toBe(composer.childNodes.length)
    composer.remove()
  })
})
