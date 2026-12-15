/**
 * Bell sheet: a page rewriting its own address does not close the sheet.
 *
 * The sheet closes when the user goes to another page. The start page also
 * changes the pathname on its own: when it lands on a session it REPLACES
 * `/chat` with `/chat/<slug>?sid=<key>`. That replace is not the user leaving,
 * and closing on it shut a sheet the user had just opened.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, render } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter, useNavigate, type NavigateFunction } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import type { RootState } from '../store'
import type { Notification } from '../types'
import { LocalOverlayRoot } from '../components/overlayRoot'
import { NotificationSheet, useNotificationSheet } from '../shell/notifications/notificationSheet'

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

const note: Notification = {
  kind: 'cron', ts: '2026-05-29T10:00:00Z', title: 'Cron Result', body: 'cron body text', acked: true,
}

function mount() {
  const store = createTestStore({ notifications: { items: [note] } as RootState['notifications'] } as Partial<RootState>)
  let sheet!: ReturnType<typeof useNotificationSheet>
  let navigate!: NavigateFunction
  function Harness() {
    sheet = useNotificationSheet()
    navigate = useNavigate()
    return <NotificationSheet sheet={sheet} />
  }
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Provider store={store}>
        <MemoryRouter initialEntries={['/chat']}>
          <LocalOverlayRoot hidden={false}><Harness /></LocalOverlayRoot>
        </MemoryRouter>
      </Provider>
    </QueryClientProvider>,
  )
  act(() => { sheet.toggle() })
  return { sheet: () => sheet, navigate: (to: string, replace: boolean) => act(() => { navigate(to, { replace }) }) }
}

describe('bell sheet and route changes', () => {
  it('stays open when the page replaces its own address', () => {
    const m = mount()
    expect(m.sheet().phase).toBe('open')
    m.navigate('/chat/my-chat?sid=k1', true)
    expect(m.sheet().phase).toBe('open')
  })

  it('closes when the user goes to another page', () => {
    const m = mount()
    m.navigate('/schedule', false)
    expect(m.sheet().phase).not.toBe('open')
  })
})
