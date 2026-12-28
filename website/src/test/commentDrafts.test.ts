import { describe, it, expect, beforeEach, vi } from 'vitest'
import {
  COMMENT_DRAFTS_KEY,
  COMMENT_DRAFT_MAX_FILES,
  commentsSaveFailed,
  dropDeliveredComments,
  loadCommentDrafts,
  persistFileComments,
  saveCommentDrafts,
  setCommentsForFile,
} from '../utils/commentDrafts'
import type { InlineComment } from '../components/CommentOverlay'
import { isDraftKey } from '../lib/paneDraftMirror'

// Instance-specific behavior only. The generic load/sanitize/cap/persist and the
// evictAfterWrite branch are covered by slotDraftStore.test.ts; these tests pin
// how commentDrafts configures the factory: the InlineComment shape guard, the
// 20-file cap, the exact storage key, and evictAfterWrite=true.

const mk = (id: string, anchor: string, text: string): InlineComment => ({ id, anchor, text })
const EVICTED_KEY = 'mc-comment-drafts-evicted'
const EVICTED_TEXT_KEY = 'mc-comment-drafts-evicted-text'

describe('commentDrafts', () => {
  beforeEach(() => { localStorage.clear() })

  it('roundtrips InlineComment drafts through the comment-drafts key', () => {
    const drafts = {
      '/a/README.md': [mk('1', 'hello', 'fix typo')],
      '/b/notes.md': [mk('2', 'world', 'add context'), mk('3', 'foo', 'rename')],
    }
    saveCommentDrafts(drafts)
    expect(loadCommentDrafts()).toEqual(drafts)
    expect(localStorage.getItem(COMMENT_DRAFTS_KEY)).toBe(JSON.stringify(drafts))
  })

  it('mirrors eviction ids but not their comment snapshots', () => {
    const file = '/mirror.md'
    saveCommentDrafts({ [file]: [mk('c1', 'a', 'text')] })
    for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
      persistFileComments(loadCommentDrafts(), `/mirror-${i}.md`, [mk(`m${i}`, 'a', 'text')])
    }
    expect(JSON.parse(localStorage.getItem(EVICTED_KEY)!)[file]).toEqual(['c1'])
    expect(isDraftKey('local', EVICTED_KEY)).toBe(true)
    expect(isDraftKey('local', EVICTED_TEXT_KEY)).toBe(false)
  })

  it('drops entries with the wrong shape (isValidComments guard)', () => {
    localStorage.setItem(COMMENT_DRAFTS_KEY, JSON.stringify({
      '/good.md': [mk('1', 'a', 'b')],
      '/bad-not-array.md': 'oops',
      '/bad-empty.md': [],
      '/bad-missing-fields.md': [{ id: 'x' }],
    }))
    expect(loadCommentDrafts()).toEqual({ '/good.md': [mk('1', 'a', 'b')] })
  })

  it('preserves optional comment fields (line/column/startOffset) across a roundtrip', () => {
    const rich: InlineComment = { id: '1', anchor: 'a', text: 't', line: 4, column: 2, startOffset: 87 }
    saveCommentDrafts({ '/a.md': [rich] })
    expect(loadCommentDrafts()['/a.md'][0]).toEqual(rich)
  })

  it('evicts oldest files past COMMENT_DRAFT_MAX_FILES, syncing back to the caller', () => {
    const drafts: Record<string, InlineComment[]> = {}
    for (let i = 0; i < COMMENT_DRAFT_MAX_FILES + 5; i++) {
      drafts[`/f${i}.md`] = [mk(`id${i}`, 'a', `c${i}`)]
    }
    saveCommentDrafts(drafts)
    expect(Object.keys(drafts).length).toBe(COMMENT_DRAFT_MAX_FILES)
    expect(drafts['/f0.md']).toBeUndefined()
    expect(drafts['/f5.md']).toBeDefined()
    expect(Object.keys(loadCommentDrafts()).length).toBe(COMMENT_DRAFT_MAX_FILES)
  })

  it('does not evict the caller when a persist throws (evictAfterWrite=true, no silent loss)', () => {
    const drafts: Record<string, InlineComment[]> = {}
    for (let i = 0; i < COMMENT_DRAFT_MAX_FILES + 5; i++) {
      drafts[`/f${i}.md`] = [mk(`id${i}`, 'a', `c${i}`)]
    }
    const orig = Storage.prototype.setItem
    Storage.prototype.setItem = () => { throw new Error('QuotaExceeded') }
    try { saveCommentDrafts(drafts) } finally { Storage.prototype.setItem = orig }
    // Persist failed, so no eviction is mirrored back — caller retains every file.
    expect(Object.keys(drafts).length).toBe(COMMENT_DRAFT_MAX_FILES + 5)
    expect(drafts['/f0.md']).toBeDefined()
  })

  it('submitting a file (setCommentsForFile with []) does not resurrect its draft on reload', () => {
    saveCommentDrafts({ '/a.md': [mk('1', 'x', 'y')] })
    const drafts = loadCommentDrafts()
    setCommentsForFile(drafts, '/a.md', [])
    saveCommentDrafts(drafts)
    expect(loadCommentDrafts()).toEqual({})
  })

  describe('persistFileComments with two copies of one file', () => {
    const FILE = '/w/notes.md'
    beforeEach(() => { saveCommentDrafts({ [FILE]: [mk('c1', 'alpha', 'first')] }) })

    it('keeps a comment another copy added since this copy loaded', () => {
      const a = loadCommentDrafts()
      const b = loadCommentDrafts()
      persistFileComments(a, FILE, [...a[FILE], mk('c2', 'beta', 'from a')])
      // B never saw c2; it edits c1 only.
      persistFileComments(b, FILE, [mk('c1', 'alpha', 'first, edited in b')])
      expect(loadCommentDrafts()[FILE]).toEqual([
        mk('c1', 'alpha', 'first, edited in b'),
        mk('c2', 'beta', 'from a'),
      ])
    })

    it('still drops a comment this copy deleted, and keeps the other copy\'s edit to another one', () => {
      saveCommentDrafts({ [FILE]: [mk('c1', 'alpha', 'first'), mk('c2', 'beta', 'second')] })
      const a = loadCommentDrafts()
      const b = loadCommentDrafts()
      persistFileComments(a, FILE, [mk('c1', 'alpha', 'first'), mk('c2', 'beta', 'second, edited in a')])
      // B deletes c1 and leaves c2 as it loaded it.
      persistFileComments(b, FILE, b[FILE].filter(c => c.id !== 'c1'))
      expect(loadCommentDrafts()[FILE]).toEqual([mk('c2', 'beta', 'second, edited in a')])
    })

    it('deleting the last comment in one copy keeps the other copy\'s new one', () => {
      const a = loadCommentDrafts()
      const b = loadCommentDrafts()
      persistFileComments(a, FILE, [...a[FILE], mk('c2', 'beta', 'from a')])
      persistFileComments(b, FILE, [])
      expect(loadCommentDrafts()[FILE]).toEqual([mk('c2', 'beta', 'from a')])
    })

    it("does not write back a comment another copy deleted when this copy left it alone", () => {
      const a = loadCommentDrafts()
      const b = loadCommentDrafts()
      persistFileComments(a, FILE, [])
      // B never saw the deletion; it adds c2 and leaves c1 as it loaded it.
      persistFileComments(b, FILE, [...b[FILE], mk('c2', 'beta', 'from b')])
      expect(loadCommentDrafts()[FILE]).toEqual([mk('c2', 'beta', 'from b')])
    })

    it('stores a comment a refused write carried once a later write sticks', () => {
      const a = loadCommentDrafts()
      const orig = Storage.prototype.setItem
      Storage.prototype.setItem = () => { throw new Error('QuotaExceeded') }
      try { persistFileComments(a, FILE, [...a[FILE], mk('c2', 'beta', 'refused')]) } finally { Storage.prototype.setItem = orig }
      persistFileComments(a, FILE, [...a[FILE], mk('c3', 'gamma', 'stored')])
      expect(loadCommentDrafts()[FILE]).toEqual([mk('c1', 'alpha', 'first'), mk('c2', 'beta', 'refused'), mk('c3', 'gamma', 'stored')])
    })

    const refusing = (run: () => void) => {
      const orig = Storage.prototype.setItem
      Storage.prototype.setItem = () => { throw new Error('QuotaExceeded') }
      try { run() } finally { Storage.prototype.setItem = orig }
    }

    it('a delivery that sticks keeps a comment a refused write left in memory, and the next save stores it', () => {
      const a = loadCommentDrafts()
      refusing(() => persistFileComments(a, FILE, [...a[FILE], mk('c3', 'gamma', 'added while sending')]))
      expect(commentsSaveFailed(FILE)).toBe(true)
      // c1 is delivered; the smaller write sticks, but c3 is still only in memory.
      expect(dropDeliveredComments(a, FILE, c => c.id === 'c1')).toBe(true)
      expect(commentsSaveFailed(FILE)).toBe(true)
      persistFileComments(a, FILE, [mk('c3', 'gamma', 'added while sending')])
      expect(loadCommentDrafts()[FILE]).toEqual([mk('c3', 'gamma', 'added while sending')])
      expect(commentsSaveFailed(FILE)).toBe(false)
    })

    it('asks before the page unloads while comments are only in memory', () => {
      const unloadAsks = () => {
        const e = new Event('beforeunload', { cancelable: true })
        window.dispatchEvent(e)
        return e.defaultPrevented
      }
      const a = loadCommentDrafts()
      refusing(() => persistFileComments(a, FILE, [...a[FILE], mk('c2', 'beta', 'x')]))
      expect(unloadAsks()).toBe(true)
      persistFileComments(a, FILE, [...a[FILE], mk('c2', 'beta', 'x')])
      expect(unloadAsks()).toBe(false)
    })

    it('a file the cap evicted keeps its earlier comments on its next save', () => {
      const a = loadCommentDrafts()
      for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
        const other = loadCommentDrafts()
        persistFileComments(other, `/w/other-${i}.md`, [mk(`o${i}`, 'x', 'y')])
      }
      expect(loadCommentDrafts()[FILE]).toBeUndefined()
      persistFileComments(a, FILE, [...a[FILE], mk('c2', 'beta', 'added after eviction')])
      expect(loadCommentDrafts()[FILE]).toEqual([mk('c1', 'alpha', 'first'), mk('c2', 'beta', 'added after eviction')])
    })

    /** The same module loaded again: another browser tab, with its own
     *  module state and the same localStorage. */
    async function otherTab() {
      vi.resetModules()
      return import('../utils/commentDrafts')
    }

    it('a file another browser tab evicted keeps its earlier comments on its next save', async () => {
      const a = loadCommentDrafts()
      const tabB = await otherTab()
      for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
        tabB.persistFileComments(tabB.loadCommentDrafts(), `/w/other-${i}.md`, [mk(`o${i}`, 'x', 'y')])
      }
      expect(loadCommentDrafts()[FILE]).toBeUndefined()
      persistFileComments(a, FILE, [...a[FILE], mk('c2', 'beta', 'added after eviction')])
      expect(loadCommentDrafts()[FILE]).toEqual([mk('c1', 'alpha', 'first'), mk('c2', 'beta', 'added after eviction')])
    })

    it('restoring an evicted file leaves out a comment another tab deleted before the eviction', async () => {
      saveCommentDrafts({ [FILE]: [mk('c1', 'alpha', 'first'), mk('c2', 'beta', 'second')] })
      const a = loadCommentDrafts()
      const tabB = await otherTab()
      const b = tabB.loadCommentDrafts()
      tabB.persistFileComments(b, FILE, b[FILE].filter(c => c.id !== 'c2'))
      for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
        tabB.persistFileComments(tabB.loadCommentDrafts(), `/w/other-${i}.md`, [mk(`o${i}`, 'x', 'y')])
      }
      expect(loadCommentDrafts()[FILE]).toBeUndefined()
      persistFileComments(a, FILE, [...a[FILE], mk('c3', 'gamma', 'added after eviction')])
      expect(loadCommentDrafts()[FILE]).toEqual([mk('c1', 'alpha', 'first'), mk('c3', 'gamma', 'added after eviction')])
    })

    it('one tab restoring an evicted file still leaves another tab\'s unchanged comment owed', () => {
      const a = loadCommentDrafts()
      const b = loadCommentDrafts()
      persistFileComments(a, FILE, [...a[FILE], mk('c2', 'beta', 'from a')])
      for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
        persistFileComments(loadCommentDrafts(), `/w/other-${i}.md`, [mk(`o${i}`, 'x', 'y')])
      }
      expect(loadCommentDrafts()[FILE]).toBeUndefined()
      // b never saw c2: its restore stores c1 and its own c3 only.
      persistFileComments(b, FILE, [...b[FILE], mk('c3', 'gamma', 'from b')])
      persistFileComments(a, FILE, [...a[FILE], mk('c4', 'delta', 'from a again')])
      expect(loadCommentDrafts()[FILE].map(c => c.id).sort()).toEqual(['c1', 'c2', 'c3', 'c4'])
    })

    it('a second eviction keeps the comments still owed from the first', () => {
      const a = loadCommentDrafts()
      const b = loadCommentDrafts()
      persistFileComments(a, FILE, [...a[FILE], mk('c2', 'beta', 'from a')])
      const evictFile = (round: number) => {
        for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
          persistFileComments(loadCommentDrafts(), `/w/other-${round}-${i}.md`, [mk(`o${round}-${i}`, 'x', 'y')])
        }
        expect(loadCommentDrafts()[FILE]).toBeUndefined()
      }
      evictFile(1)
      persistFileComments(b, FILE, [...b[FILE], mk('c3', 'gamma', 'from b')])
      evictFile(2)
      persistFileComments(a, FILE, [...a[FILE], mk('c4', 'delta', 'from a again')])
      expect(loadCommentDrafts()[FILE].map(c => c.id).sort()).toEqual(['c1', 'c2', 'c4'])
    })

    it('restoring an evicted file keeps the text another tab edited before the eviction', async () => {
      const a = loadCommentDrafts()
      const tabB = await otherTab()
      const b = tabB.loadCommentDrafts()
      tabB.persistFileComments(b, FILE, [mk('c1', 'alpha', 'edited in b')])
      for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
        tabB.persistFileComments(tabB.loadCommentDrafts(), `/w/other-${i}.md`, [mk(`o${i}`, 'x', 'y')])
      }
      expect(loadCommentDrafts()[FILE]).toBeUndefined()
      persistFileComments(a, FILE, [...a[FILE], mk('c2', 'beta', 'added after eviction')])
      expect(loadCommentDrafts()[FILE]).toEqual([mk('c1', 'alpha', 'edited in b'), mk('c2', 'beta', 'added after eviction')])
    })

    it('keeps eviction snapshots behind the ids an older tab still marks as owed', async () => {
      const a = loadCommentDrafts()
      const tabB = await otherTab()
      const b = tabB.loadCommentDrafts()
      tabB.persistFileComments(b, FILE, [mk('c1', 'alpha', 'edited in b')])
      for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
        tabB.persistFileComments(tabB.loadCommentDrafts(), `/w/other-${i}.md`, [mk(`o${i}`, 'x', 'y')])
      }
      const ids = JSON.parse(localStorage.getItem(EVICTED_KEY)!)[FILE]
      expect(ids).toEqual(['c1'])
      localStorage.setItem(EVICTED_KEY, JSON.stringify({ [FILE]: ids }))
      persistFileComments(a, FILE, [...a[FILE], mk('c2', 'beta', 'added after eviction')])
      expect(loadCommentDrafts()[FILE]).toEqual([
        mk('c1', 'alpha', 'edited in b'),
        mk('c2', 'beta', 'added after eviction'),
      ])
    })

    it('ignores a snapshot after an older tab settles its id', async () => {
      const a = loadCommentDrafts()
      const tabB = await otherTab()
      const b = tabB.loadCommentDrafts()
      tabB.persistFileComments(b, FILE, [mk('c1', 'alpha', 'edited in b')])
      for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
        tabB.persistFileComments(tabB.loadCommentDrafts(), `/w/other-${i}.md`, [mk(`o${i}`, 'x', 'y')])
      }
      expect(JSON.parse(localStorage.getItem(EVICTED_KEY)!)[FILE]).toEqual(['c1'])
      localStorage.setItem(EVICTED_KEY, '{}')
      persistFileComments(a, FILE, [...a[FILE], mk('c2', 'beta', 'added after eviction')])
      expect(loadCommentDrafts()[FILE]).toEqual([mk('c2', 'beta', 'added after eviction')])
    })

    it('does not settle a newer evicted edit when a stale copy submits its old text', () => {
      const a = loadCommentDrafts()
      const b = loadCommentDrafts()
      persistFileComments(b, FILE, [mk('c1', 'alpha', 'edited in b')])
      for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
        persistFileComments(loadCommentDrafts(), `/w/other-${i}.md`, [mk(`o${i}`, 'x', 'y')])
      }
      dropDeliveredComments(a, FILE, c => c.text === 'first')
      persistFileComments(b, FILE, b[FILE])
      expect(loadCommentDrafts()[FILE]).toEqual([mk('c1', 'alpha', 'edited in b')])
    })

    it('keeps earlier snapshots when the newest file text exceeds storage', () => {
      const a = loadCommentDrafts()
      for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
        persistFileComments(loadCommentDrafts(), `/w/first-${i}.md`, [mk(`f${i}`, 'x', 'y')])
      }
      expect(JSON.parse(localStorage.getItem(EVICTED_TEXT_KEY)!)[FILE].c1).toEqual(mk('c1', 'alpha', 'first'))

      const newest = '/w/newest.md'
      persistFileComments(loadCommentDrafts(), newest, [mk('new', 'x', 'new text')])
      const orig = Storage.prototype.setItem
      Storage.prototype.setItem = function (key: string, value: string) {
        if (key === EVICTED_TEXT_KEY && value.includes(newest)) throw new Error('QuotaExceeded')
        return orig.call(this, key, value)
      }
      try {
        for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
          persistFileComments(loadCommentDrafts(), `/w/second-${i}.md`, [mk(`s${i}`, 'x', 'y')])
        }
      } finally { Storage.prototype.setItem = orig }
      expect(JSON.parse(localStorage.getItem(EVICTED_TEXT_KEY)!)[FILE].c1).toEqual(mk('c1', 'alpha', 'first'))
      expect(JSON.parse(localStorage.getItem(EVICTED_KEY)!)[newest]).toEqual(['new'])
      expect(a[FILE]).toEqual([mk('c1', 'alpha', 'first')])
    })

    it('keeps a still-owed snapshot when a file evicted again cannot store its new text', () => {
      const a = loadCommentDrafts()
      persistFileComments(loadCommentDrafts(), FILE, [mk('c1', 'alpha', 'edited')])
      for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
        persistFileComments(loadCommentDrafts(), `/w/first-${i}.md`, [mk(`f${i}`, 'x', 'y')])
      }
      persistFileComments(loadCommentDrafts(), FILE, [mk('c2', 'beta', 'later')])
      expect(loadCommentDrafts()[FILE]).toEqual([mk('c2', 'beta', 'later')])
      const orig = Storage.prototype.setItem
      Storage.prototype.setItem = function (key: string, value: string) {
        if (key === EVICTED_TEXT_KEY && value.includes('later')) throw new Error('QuotaExceeded')
        return orig.call(this, key, value)
      }
      try {
        for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
          persistFileComments(loadCommentDrafts(), `/w/second-${i}.md`, [mk(`s${i}`, 'x', 'y')])
        }
      } finally { Storage.prototype.setItem = orig }
      expect(loadCommentDrafts()[FILE]).toBeUndefined()
      persistFileComments(a, FILE, a[FILE])
      expect(loadCommentDrafts()[FILE]).toContainEqual(mk('c1', 'alpha', 'edited'))
    })

    it('an eviction record holding ids only still restores the caller\'s unchanged comments', () => {
      const a = loadCommentDrafts()
      for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
        persistFileComments(loadCommentDrafts(), `/w/other-${i}.md`, [mk(`o${i}`, 'x', 'y')])
      }
      expect(loadCommentDrafts()[FILE]).toBeUndefined()
      localStorage.setItem(EVICTED_KEY, JSON.stringify({ [FILE]: ['c1'] }))
      persistFileComments(a, FILE, [...a[FILE], mk('c2', 'beta', 'added after eviction')])
      expect(loadCommentDrafts()[FILE]).toEqual([mk('c1', 'alpha', 'first'), mk('c2', 'beta', 'added after eviction')])
    })

    it('gives up snapshots to store ids after an eviction ids write is refused', () => {
      const a = loadCommentDrafts()
      localStorage.setItem(EVICTED_TEXT_KEY, JSON.stringify({
        '/w/earlier.md': { earlier: mk('earlier', 'x', 'snapshot') },
      }))
      const orig = Storage.prototype.setItem
      Storage.prototype.setItem = function (key: string, value: string) {
        if (key === EVICTED_KEY && localStorage.getItem(EVICTED_TEXT_KEY) !== null) {
          throw new Error('QuotaExceeded')
        }
        return orig.call(this, key, value)
      }
      try {
        for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
          persistFileComments(loadCommentDrafts(), `/w/other-${i}.md`, [mk(`o${i}`, 'x', 'y')])
        }
      } finally { Storage.prototype.setItem = orig }
      expect(loadCommentDrafts()[FILE]).toBeUndefined()
      expect(JSON.parse(localStorage.getItem(EVICTED_KEY)!)[FILE]).toEqual(['c1'])
      expect(localStorage.getItem(EVICTED_TEXT_KEY)).toBeNull()
      persistFileComments(a, FILE, a[FILE])
      expect(loadCommentDrafts()[FILE]).toEqual([mk('c1', 'alpha', 'first')])
    })

    it('an eviction record refused with its comments still keeps their ids', () => {
      const a = loadCommentDrafts()
      const orig = Storage.prototype.setItem
      Storage.prototype.setItem = function (key: string, value: string) {
        if (key === EVICTED_TEXT_KEY && value.includes('alpha')) throw new Error('QuotaExceeded')
        return orig.call(this, key, value)
      }
      try {
        for (let i = 0; i < COMMENT_DRAFT_MAX_FILES; i++) {
          persistFileComments(loadCommentDrafts(), `/w/other-${i}.md`, [mk(`o${i}`, 'x', 'y')])
        }
      } finally { Storage.prototype.setItem = orig }
      expect(loadCommentDrafts()[FILE]).toBeUndefined()
      expect(JSON.parse(localStorage.getItem(EVICTED_KEY)!)[FILE]).toEqual(['c1'])
      persistFileComments(a, FILE, [...a[FILE], mk('c2', 'beta', 'added after eviction')])
      expect(loadCommentDrafts()[FILE]).toEqual([mk('c1', 'alpha', 'first'), mk('c2', 'beta', 'added after eviction')])
    })

    it('reports a failed save per entry until a later save of it sticks', () => {
      const a = loadCommentDrafts()
      const orig = Storage.prototype.setItem
      Storage.prototype.setItem = () => { throw new Error('QuotaExceeded') }
      let ok: unknown
      try { ok = persistFileComments(a, FILE, [...a[FILE], mk('c2', 'beta', 'x')]) } finally { Storage.prototype.setItem = orig }
      expect(ok).toBe(false)
      expect(commentsSaveFailed(FILE)).toBe(true)
      expect(commentsSaveFailed('/w/other.md')).toBe(false)
      expect(persistFileComments(a, FILE, a[FILE])).toBe(true)
      expect(commentsSaveFailed(FILE)).toBe(false)
    })
  })
})
