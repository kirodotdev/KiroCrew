import { describe, it, expect, beforeEach, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import { i18nT } from '../i18n/t'
import type { RootState } from '../store'
import type { Notification } from '../types'

/**
 * The dismiss dust effect is its own chunk, together with the animation library
 * under it. The feed loads it with the first dismissal, so the dashboard's first
 * load does not carry it. A chunk that will not load dismisses the row without the
 * effect, and the next dismissal calls `import()` again.
 */

const chunk = vi.hoisted(() => ({ imports: 0, fail: false, rows: [] as (HTMLElement | null)[] }))
vi.mock('../lib/disintegrate', () => {
  chunk.imports += 1
  if (chunk.fail) throw new TypeError('Importing a module script failed.')
  return { disintegrate: async (row: HTMLElement | null) => { chunk.rows.push(row) } }
})

const mockDeleteNotification = vi.fn().mockResolvedValue({})
vi.mock('../api/client', () => ({
  api: {
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    ackNotification: vi.fn().mockResolvedValue({}),
    deleteNotification: (...args: unknown[]) => mockDeleteNotification(...args),
    clearNotifications: vi.fn().mockResolvedValue({}),
    updateNotificationChannelSettings: vi.fn().mockResolvedValue({}),
  },
}))

import NotificationFeed from '../components/notifications/NotificationFeed'

/** How many times the effect's module was evaluated by importing the feed. */
const importsWithTheFeed = chunk.imports

const DISMISS = () => i18nT('components.notifications.notificationFeed.dismiss_notification')
const note = (ts: string, title: string): Notification => ({ kind: 'cron', ts, title, body: 'body', acked: false })
const rowOf = (title: string) => screen.getByText(title).closest('[data-notif-row]') as HTMLElement

beforeEach(() => {
  localStorage.clear()
  mockDeleteNotification.mockReset().mockResolvedValue({})
})

describe('the dismiss effect chunk', () => {
  it('is not loaded by importing the feed', () => {
    expect(importsWithTheFeed, `importing NotificationFeed evaluated lib/disintegrate ${importsWithTheFeed} time(s); it belongs in its own chunk`).toBe(0)
  })

  it('loads with the first dismissal; a chunk that will not load still dismisses the row', async () => {
    const store = createTestStore({
      notifications: { items: [note('2026-07-24T11:00:00Z', 'First note'), note('2026-07-24T10:59:00Z', 'Second note')], clearSeq: 0 } as RootState['notifications'],
    })
    renderWithProviders(<NotificationFeed selectedTs={null} onSelect={() => {}} variant="panel" />, { store })
    expect(chunk.imports).toBe(0)

    chunk.fail = true
    fireEvent.click(within(rowOf('First note')).getByRole('button', { name: DISMISS() }))
    // Behind the feed's import() of lib/disintegrate, so the wait allows 5000 ms.
    await waitFor(() => expect(screen.queryByText('First note')).toBeNull(), { timeout: 5000 })
    expect(mockDeleteNotification).toHaveBeenCalledTimes(1)
    expect(chunk.rows).toEqual([])
    expect(chunk.imports).toBe(1)

    chunk.fail = false
    const second = rowOf('Second note')
    fireEvent.click(within(second).getByRole('button', { name: DISMISS() }))
    // Behind the same import(), now loading the chunk for the first time.
    await waitFor(() => expect(mockDeleteNotification).toHaveBeenCalledTimes(2), { timeout: 5000 })
    expect(chunk.rows).toEqual([second])
    expect(chunk.imports).toBe(2)
  })
})
