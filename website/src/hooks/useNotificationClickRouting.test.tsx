/**
 * A click on an OS notification banner opens what the banner is about: the
 * session for a note that has a slot, otherwise the note's own dashboard path.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { renderHook } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation } from 'react-router-dom'
import type { ReactNode } from 'react'

const switchSlot = vi.hoisted(() => vi.fn((arg: unknown) => ({ type: 'zzq/switchSlot', payload: arg })))
vi.mock('../store/chatSlice', async (importOriginal) => {
  const real = await importOriginal<Record<string, unknown>>()
  return { ...real, switchSlot }
})

import { store } from '../store'
import { emitNotificationClick } from '../lib/notificationClick'
import { useNotificationClickRouting } from './useNotificationClickRouting'

function harness() {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <Provider store={store}>
      <MemoryRouter initialEntries={['/settings']}>{children}</MemoryRouter>
    </Provider>
  )
  return renderHook(
    () => {
      useNotificationClickRouting()
      return useLocation().pathname
    },
    { wrapper },
  )
}

beforeEach(() => {
  switchSlot.mockClear()
})

describe('useNotificationClickRouting', () => {
  it('switches to the session and shows the chat page', () => {
    const { result } = harness()
    emitNotificationClick({ slot: 'cron-ab12cd34', url: '/' })
    expect(switchSlot).toHaveBeenCalledWith({ key: 'cron-ab12cd34', announceOnMissing: true, gesture: true })
    return vi.waitFor(() => expect(result.current).toBe('/chat'))
  })

  it('goes to the deep link of a note that has no session', () => {
    const { result } = harness()
    emitNotificationClick({ url: '/notifications' })
    expect(switchSlot).not.toHaveBeenCalled()
    return vi.waitFor(() => expect(result.current).toBe('/notifications'))
  })

  it('ignores a link that leaves the dashboard', () => {
    const { result } = harness()
    emitNotificationClick({ url: '//evil.example/x' })
    emitNotificationClick({ url: 'https://evil.example/x' })
    expect(switchSlot).not.toHaveBeenCalled()
    expect(result.current).toBe('/settings')
  })

  it('stops listening once unmounted', () => {
    const { unmount } = harness()
    unmount()
    emitNotificationClick({ slot: 'cron-ab12cd34' })
    expect(switchSlot).not.toHaveBeenCalled()
  })
})
