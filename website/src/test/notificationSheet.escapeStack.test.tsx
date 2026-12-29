/**
 * Bell sheet: Escape answers through the Escape stack (issue #25202).
 *
 * The sheet used to close from its own document bubble listener, which ran
 * after the stack's document capture listener: with a lower layer open (the
 * sidebar flyout), one Escape closed that layer and left the sheet open. Now
 * the sheet is the newer layer, so one Escape closes only the top thing (the
 * open detail, then the sheet), and the next press reaches the layer below.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import type { RootState } from '../store'
import type { Notification } from '../types'
import { LocalOverlayRoot } from '../components/overlayRoot'
import { NotificationSheet, useNotificationSheet } from '../shell/notifications/notificationSheet'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { LAZY_ROUTE_CHUNK } from './lazyRouteChunk'

/** A lower Escape layer, as the sidebar flyout registers one. */
function FlyoutBelow({ log }: { log: string[] }) {
  useEscapeLayer(true, () => { log.push('flyout'); return 'take' }, ESCAPE_PRIORITY.flyout)
  return null
}

vi.mock('../api/client', () => ({
  api: {
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    ackNotification: vi.fn().mockResolvedValue({}),
    deleteNotification: vi.fn().mockResolvedValue({}),
    cronToChat: vi.fn().mockResolvedValue({}),
    taskRunToChat: vi.fn().mockResolvedValue({}),
    resolveApproval: vi.fn().mockResolvedValue({}),
  },
}))

vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <span>{content}</span>,
  Lightbox: () => null,
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: query === '(prefers-color-scheme: dark)',
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
  })),
})
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

const first: Notification = {
  kind: 'cron', ts: '2026-05-29T10:00:00Z', title: 'Cron Result', body: 'cron body text', acked: true,
}
const second: Notification = {
  kind: 'hook', ts: '2026-05-29T09:00:00Z', title: 'Hook Fired', body: 'hook body text', acked: true,
}

function mount(below: string[]) {
  const store = createTestStore({ notifications: { items: [first, second] } as RootState['notifications'] } as Partial<RootState>)
  let sheet!: ReturnType<typeof useNotificationSheet>
  function Harness() {
    sheet = useNotificationSheet()
    return <NotificationSheet sheet={sheet} />
  }
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Provider store={store}>
        <MemoryRouter initialEntries={['/chat']}>
          <LocalOverlayRoot hidden={false}><FlyoutBelow log={below} /><Harness /></LocalOverlayRoot>
        </MemoryRouter>
      </Provider>
    </QueryClientProvider>,
  )
  return { store, sheet: () => sheet, open: (ts: string) => act(() => { sheet.openPanelOn(ts) }) }
}

beforeEach(() => {
  localStorage.clear()
})

const escape = (el: Element | Document = document.body) => act(() => { fireEvent.keyDown(el, { key: 'Escape' }) })

describe('bell sheet Escape on the Escape stack', () => {
  it('one Escape closes only the sheet over a lower layer; the next reaches that layer', () => {
    const log: string[] = []
    const { sheet } = mount(log)
    act(() => { sheet().toggle() })
    expect(sheet().open).toBe(true)

    escape()
    expect(sheet().open).toBe(false)
    expect(log).toEqual([])

    escape()
    expect(log).toEqual(['flyout'])
  })

  it('one Escape closes only the open detail; the sheet stays', () => {
    const log: string[] = []
    const { sheet, open } = mount(log)
    open(second.ts)
    expect(sheet().selectedTs).toBe(second.ts)

    escape()
    expect(sheet().selectedTs).toBeNull()
    expect(sheet().open).toBe(true)
    expect(log).toEqual([])
  })

  it('one Escape closes the sheet once Smart notification goes off with a card open', () => {
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={new QueryClient()}><Provider store={createTestStore()}><MemoryRouter>{children}</MemoryRouter></Provider></QueryClientProvider>
    )
    const { result, rerender } = renderHook(({ smart }) => useNotificationSheet(smart), { wrapper, initialProps: { smart: true } })
    act(() => { result.current.toggle() })
    act(() => { result.current.setInboxOpenId('note:1') })
    expect(result.current.inboxOpenId).toBe('note:1')

    rerender({ smart: false })
    expect(result.current.inboxOpenId).toBeNull()
    escape()
    expect(result.current.open).toBe(false)
  })

  it('an Escape on an armed Clear control disarms it and keeps the sheet', async () => {
    const log: string[] = []
    const { sheet } = mount(log)
    act(() => { sheet().toggle() })
    // The feed loads with the sheet's first opening.
    const clear = await screen.findByRole('button', { name: /Clear all notifications/i }, LAZY_ROUTE_CHUNK)
    fireEvent.click(clear)
    expect(clear).toHaveAttribute('data-armed')

    escape(clear)
    expect(clear).not.toHaveAttribute('data-armed')
    expect(sheet().open).toBe(true)
    expect(log).toEqual([])
  })
})
