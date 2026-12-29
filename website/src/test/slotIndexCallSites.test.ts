/**
 * The two slot lookups that ran per websocket frame now read the shared index
 * (store/slotIndex.ts) instead of walking `dashboard.slots` themselves:
 * `teamRoots` built a whole-list Map per call and `quietsWorkerChat` scanned
 * the list with `find`. Both resolve a repeated key to its first row, as
 * `find` did; the Map `teamRoots` built took the last row, so its walk now
 * agrees with every other slot lookup.
 */
import { describe, it, expect, vi } from 'vitest'
import { teamRoots } from '../pages/chat/command-center/model'
import { quietsWorkerChat, quietsWorkerNote } from '../hooks/quietWorkerChats'
import type { ChatSlot, Notification } from '../types'

const row = (key: string, fields: Partial<ChatSlot> = {}) => ({ key, title: key, ...fields }) as unknown as ChatSlot

describe('teamRoots', () => {
  it('walks the creator chain nearest first', () => {
    const slots = [
      row('worker', { created_by: 'conductor' }),
      row('conductor', { created_by: 'root' }),
      row('root'),
    ]
    expect(teamRoots(slots, 'worker')).toEqual(['worker', 'conductor', 'root'])
    expect(teamRoots(slots, 'conductor')).toEqual(['conductor', 'root'])
    expect(teamRoots(slots, 'root')).toEqual(['root'])
  })

  it('returns the key alone for a slot missing from the list', () => {
    expect(teamRoots([row('other')], 'unknown')).toEqual(['unknown'])
  })

  it('stops on a cycle in created_by', () => {
    const slots = [row('a', { created_by: 'b' }), row('b', { created_by: 'a' })]
    expect(teamRoots(slots, 'a')).toEqual(['a', 'b'])
  })

  it('strips the dashboard scope from the key and from each creator', () => {
    const slots = [row('worker', { created_by: 'dashboard:conductor' }), row('conductor')]
    expect(teamRoots(slots, 'dashboard:worker')).toEqual(['worker', 'conductor'])
  })

  it('resolves a repeated key to its first row, as the shared index does', () => {
    const slots = [
      row('worker', { created_by: 'first' }),
      row('worker', { created_by: 'second' }),
      row('first'),
      row('second'),
    ]
    expect(teamRoots(slots, 'worker')).toEqual(['worker', 'first'])
  })

  it('does not build a list of its own per call', () => {
    const slots = [row('worker', { created_by: 'root' }), row('root')]
    const mapped = vi.spyOn(slots, 'map')
    expect(teamRoots(slots, 'worker')).toEqual(['worker', 'root'])
    expect(mapped).not.toHaveBeenCalled()
    mapped.mockRestore()
  })
})

describe('quietsWorkerChat', () => {
  const WORKER = row('worker', { created_by: 'conductor' })
  const OWN = row('own')

  it('quiets a worker chat and leaves the person\'s own chat alone', () => {
    const slots = [OWN, WORKER]
    expect(quietsWorkerChat(slots, 'worker', true)).toBe(true)
    expect(quietsWorkerChat(slots, 'own', true)).toBe(false)
    // A slot missing from the list is unknown, so it keeps its signals.
    expect(quietsWorkerChat(slots, 'gone', true)).toBe(false)
    expect(quietsWorkerChat(slots, 'worker', false)).toBe(false)
    expect(quietsWorkerChat(slots, null, true)).toBe(false)
  })

  it('keeps the first row when a key repeats, as find did', () => {
    const slots = [row('dup'), row('dup', { created_by: 'conductor' })]
    expect(quietsWorkerChat(slots, 'dup', true)).toBe(false)
  })

  it('does not scan the slot list itself', () => {
    const slots = [OWN, WORKER]
    const found = vi.spyOn(slots, 'find')
    expect(quietsWorkerChat(slots, 'worker', true)).toBe(true)
    expect(found).not.toHaveBeenCalled()
    found.mockRestore()
  })

  it('leaves a note that waits on the person unquieted', () => {
    const slots = [WORKER]
    const note = (fields: Partial<Notification>) => ({ slot: 'worker', ...fields } as Notification)
    expect(quietsWorkerNote(slots, note({}), true)).toBe(true)
    expect(quietsWorkerNote(slots, note({ kind: 'approval' }), true)).toBe(false)
    expect(quietsWorkerNote(slots, note({ priority: 'critical' }), true)).toBe(false)
    expect(quietsWorkerNote(slots, note({ asks_user: true }), true)).toBe(false)
  })
})
