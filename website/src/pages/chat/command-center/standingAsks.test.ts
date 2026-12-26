/**
 * Which questions of a work ledger the bell lists, and when a reply's choices are the
 * same wait. The gateway's inbox route reads the same table
 * (`test/test_notification_inbox_person_asks.py`), so the two lists cannot differ.
 */
import { describe, expect, it } from 'vitest'
import table from '../../../../../test/fixtures/inbox_person_ask_cases.json'
import type { ChatSlot, Notification } from '../../../types'
import { buildInboxItems } from '../../../components/notifications/notificationInboxModel'
import { serverIdsFor } from '../../../components/notifications/inboxBriefModel'
import { buildCommandCenter, fleetSources, standingAsks } from './model'

const listed = (slots: ChatSlot[], notes: Notification[]) => {
  const { attention } = buildCommandCenter({ root: null, subagents: {}, workflows: [], approvals: [], ...fleetSources(slots, true), questions: standingAsks(slots) }, 0)
  const byKey = new Map(slots.map(s => [s.key, s]))
  return buildInboxItems({ attention, notes, marks: { retiredApprovals: {}, dismissFailed: {} }, slots })
    .map(item => serverIdsFor(item, byKey)[0]).sort()
}

describe('standingAsks', () => {
  it.each(table.cases.map(c => [c.name, c] as const))('%s', (_name, c) => {
    const rows = c.rows.map(r => ({ messages: 1, running: false, ...r })) as unknown as ChatSlot[]
    const notes = ('notes' in c ? c.notes : []) as unknown as Notification[]
    expect(listed(rows, notes)).toEqual([...c.expect].sort())
  })
})
