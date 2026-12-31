/**
 * The notes that may raise an OS toast are selected through a memoized
 * selector, not filtered in the selector body: the root calls this hook, so
 * the body ran on every store notification, stream traffic included.
 */
import { describe, it, expect } from 'vitest'
import { selectAnnouncingNotes } from '../hooks/useNativeNotification'
import type { Notification } from '../types'
import type { RootState } from '../store'

const note = (ts: string, fields: Partial<Notification> = {}) =>
  ({ ts, title: ts, body: '', acked: false, ...fields } as Notification)

const stateOf = (items: Notification[]) => ({ notifications: { items } } as unknown as RootState)

describe('selectAnnouncingNotes', () => {
  it('keeps the unacked, unsilenced, non-quiet notes in store order', () => {
    const keep1 = note('1')
    const keep2 = note('4')
    const items = [
      keep1,
      note('2', { acked: true }),
      note('3', { quiet: true }),
      keep2,
      note('5', { silenced: true, priority: 'passive' }),
    ]
    expect(selectAnnouncingNotes(stateOf(items))).toEqual([keep1, keep2])
  })

  it('leaves out a note the gateway held, whatever the setting says now', () => {
    const held = note('1', { inbox: 'held' })
    const unstamped = note('2')
    const waiting = note('3', { inbox: 'waiting' })
    expect(selectAnnouncingNotes(stateOf([held, unstamped, waiting]))).toEqual([unstamped, waiting])
  })

  it('does not re-run the filter while the notes slice is unchanged', () => {
    const items = [note('1'), note('2', { acked: true })]
    const state = stateOf(items)
    const before = selectAnnouncingNotes.recomputations()
    const first = selectAnnouncingNotes(state)
    // A fresh state object over the SAME items array, which is what an
    // unrelated dispatch produces.
    const second = selectAnnouncingNotes(stateOf(items))
    expect(second).toBe(first)
    expect(selectAnnouncingNotes.recomputations()).toBe(before + 1)
  })

  it('re-runs when the notes slice changes', () => {
    const state = stateOf([note('1')])
    const before = selectAnnouncingNotes.recomputations()
    selectAnnouncingNotes(state)
    selectAnnouncingNotes(stateOf([note('1'), note('2')]))
    expect(selectAnnouncingNotes.recomputations()).toBe(before + 2)
  })
})
