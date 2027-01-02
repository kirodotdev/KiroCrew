/**
 * Feature: chat-virtualizer -- two lists of one chat on one scroller.
 *
 * A chat page can draw the chat's newest rows or a window of rows far above
 * them. Both are lists of the same chat: they share their rows' measured
 * heights (`heightScopeKey`) and the scroller, but not the position. These
 * cases pin what the change from one list to the other does: where the new list
 * opens (`entryRow`), what is stored as the chat's reading position
 * (`positionKey`), and that the offsets are those of the rows drawn.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { HeightCache } from '../hooks/virtualizer/HeightCache'
import { loadScrollAnchor, saveScrollAnchor } from '../hooks/virtualizer/ScrollAnchorCache'
import { closeList, openList, rows, SCREEN, type ListProps } from './flowList'

const heightScopeKey = 'chat:w1'
/** Rows far above the live end are shorter here, so a list priced with the
 *  other list's rows shows at once. */
const LIVE = 100
const OLD = 60
const heightOf = (id: string) => (id.startsWith('old') ? OLD : LIVE)

const live = (over: Partial<ListProps> = {}): ListProps => ({ items: rows('live', 50), sessionId: 'chat', heightScopeKey, ...over })
/** A list of `n` old rows that opens at row 20, or where `entry` says. */
const old = (entry: { index: number; top?: number } | null = { index: 20 }, n = 50): ListProps =>
  ({ items: rows('old', n), sessionId: 'chat#1', heightScopeKey, positionKey: null, followOutput: false, entryRow: () => entry })
const open = (list = live()) => openList(list, heightOf)

describe('useVirtualChat: two lists of one chat', () => {
  beforeEach(() => { localStorage.clear(); vi.useFakeTimers() })
  afterEach(() => { closeList(); vi.useRealTimers() })

  describe('where the new list opens', () => {
    it('shows the named row in the middle from its first commit, and mounts no row of the end', () => {
      const t = open()
      const commits = t.show(old())
      expect(commits[0].screen).toContainEqual({ id: 'old20', top: (SCREEN - OLD) / 2 })
      for (const c of commits) expect(c.mounted).not.toContain('old49')
      expect(t.api().isAtBottom).toBe(false)
      expect(t.api().restoreGate).toBe(false)
    })

    it('does not follow rows that arrive below it', () => {
      const t = open()
      t.show(old())
      t.settle()
      const before = t.screen()
      t.show(old(undefined, 60))
      t.settle()
      expect(t.screen()).toEqual(before)
    })

    it('holds the row at the place on screen the caller names, while the rows above it are measured', () => {
      const t = open()
      t.show(old({ index: 20, top: 37 }))
      expect(t.api().restoreGate).toBe(false)
      t.settle()
      expect(t.screen()).toContainEqual({ id: 'old20', top: 37 })
    })

    it('opens at the end when the caller names no row', () => {
      const t = open()
      t.show(old(null))
      t.settle()
      expect(t.screen().at(-1)).toEqual({ id: 'old49', top: SCREEN - OLD })
    })
  })

  it('prices each list with its own rows when both have the same number of them', () => {
    // An earlier visit measured both.
    const seen = new HeightCache(heightScopeKey)
    for (const { id } of [...rows('live', 50), ...rows('old', 50)]) seen.set(id, heightOf(id))
    seen.flush()
    const t = open()
    expect(t.api().totalHeight).toBe(50 * LIVE)
    t.show(old())
    expect(t.api().totalHeight).toBe(50 * OLD)
    t.show(live())
    expect(t.api().totalHeight).toBe(50 * LIVE)
  })

  describe('the stored reading position', () => {
    it('is neither read nor written for a list that keeps none', () => {
      saveScrollAnchor('chat', { key: 'live10', top: 0 })
      saveScrollAnchor('chat#1', { key: 'old10', top: 0 })
      const t = open(old(null))
      expect(t.screen().at(-1)?.id).toBe('old49')
      t.readAt(1000)
      t.readAt(99_999)
      expect(loadScrollAnchor('chat')).toEqual({ key: 'live10', top: 0 })
      expect(loadScrollAnchor('chat#1')).toEqual({ key: 'old10', top: 0 })
    })

    it('goes to the list the reader leaves, and the next list of the chat opens at its end', () => {
      const t = open()
      // The save is still waiting when the other list takes over.
      t.readAt(1020, 40)
      expect(loadScrollAnchor('chat')).toBeNull()
      t.show(old())
      expect(loadScrollAnchor('chat')).toEqual({ key: 'live10', top: -20 })

      t.settle()
      t.readAt(600)
      t.show(live({ sessionId: 'chat#2', positionKey: 'chat' }))
      t.settle()
      expect(t.screen().at(-1)?.id).toBe('live49')
    })

    it('is written again when one list stops keeping it and then keeps it', () => {
      const t = open()
      t.readAt(1020)
      expect(loadScrollAnchor('chat')).toEqual({ key: 'live10', top: -20 })

      // The caller forgets the position while this list keeps none.
      t.show(live({ positionKey: null }))
      localStorage.clear()
      t.readAt(1500)
      expect(loadScrollAnchor('chat')).toBeNull()

      t.show(live())
      t.readAt(1020)
      expect(loadScrollAnchor('chat')).toEqual({ key: 'live10', top: -20 })
    })
  })
})
