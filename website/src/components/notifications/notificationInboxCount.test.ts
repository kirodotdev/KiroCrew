import { describe, expect, it } from 'vitest'
import type { Notification } from '../../types'
import unreadCases from '../../../../test/fixtures/inbox_unread_cases.json'
import { noteCountsUnread } from './notificationInboxCount'

describe('the unread rule the gateway counts by', () => {
  it('gives every case of the shared table', () => {
    for (const c of unreadCases.cases) expect(noteCountsUnread(c.note as Partial<Notification> as Notification, c.on), c.name).toBe(c.unread)
  })
})
