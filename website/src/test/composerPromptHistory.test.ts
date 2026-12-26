import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'
import {
  livePromptHistoryCursor,
  promptHistoryAtOldest,
  promptHistoryFromMessages,
  promptHistoryKeyEngages,
  promptHistoryWithAttempts,
  replayPromptHistory,
  samePromptHistory,
  stepPromptHistory,
  type PromptHistoryCursor,
  type PromptHistoryItem,
  withPromptTail,
} from '../components/composerPromptHistory'
import type { ChatMessage } from '../types'
import type { PasteBlock } from '../utils/pasteTokens'

/** Walk `keys` from a fresh composer holding `draft`, returning each text shown. */
function walk(items: PromptHistoryItem[], draft: string, keys: ('older' | 'newer')[]) {
  let cursor: PromptHistoryCursor | null = null
  let text = draft
  const shown: string[] = []
  for (const key of keys) {
    const step = stepPromptHistory(items, livePromptHistoryCursor(cursor, text), key, text)
    if (!step) { shown.push('<native>'); continue }
    cursor = step.cursor
    text = step.text
    shown.push(text)
  }
  return { shown, cursor, text }
}

function user(content: string, meta?: Record<string, unknown>): ChatMessage {
  return { role: 'user', content, cls: 'msg msg-u', ...(meta ? { meta } : {}) }
}

/** Prompt-history entries with no id, the shape a list without ids takes. */
function hist(...texts: string[]): PromptHistoryItem[] {
  return texts.map(text => ({ text }))
}

/** Prompt-history entries that all share one id, as a `ts:` id run does. */
function sameId(id: string, ...texts: string[]): PromptHistoryItem[] {
  return texts.map(text => ({ text, id }))
}

const legacyPasteToken = '[ Paste #1 · 4 lines ]'
const newerPaste: PasteBlock = { id: '', seq: 1, lines: 4, content: 'newer\npaste\nblock\ncontent' }
const olderPaste: PasteBlock = { id: '', seq: 1, lines: 4, content: 'older\npaste\nblock\ncontent' }

describe('promptHistoryKeyEngages', () => {
  it('lets ↑ recall only from an empty composer while not browsing', () => {
    expect(promptHistoryKeyEngages('older', '', 0, false)).toBe(true)
    // A draft, with the caret at its very start or on its first line, keeps ↑.
    expect(promptHistoryKeyEngages('older', 'draft', 0, false)).toBe(false)
    expect(promptHistoryKeyEngages('older', 'line 1\nline 2', 3, false)).toBe(false)
    expect(promptHistoryKeyEngages('older', '[ Paste #1 · 4 lines ]', 0, false)).toBe(false)
  })

  it('keeps walking older from the first line of a recalled prompt', () => {
    expect(promptHistoryKeyEngages('older', 'line 1\nline 2', 3, true)).toBe(true)
    expect(promptHistoryKeyEngages('older', 'line 1\nline 2', 9, true)).toBe(false)
  })
})

describe('replayPromptHistory', () => {
  const sent = hist('first', 'second', 'third')

  it('lands where the same keys pressed one by one land', () => {
    const keys: ('older' | 'newer')[] = ['older', 'older', 'newer', 'older', 'older', 'older']
    expect(replayPromptHistory(sent, null, keys, 'draft', 'draft'.length)!.text).toBe(walk(sent, 'draft', keys).text)
  })

  it('continues past ↓ while not browsing', () => {
    const keys: ('older' | 'newer')[] = ['older', 'newer', 'newer', 'older']
    const expected = walk(sent, '', keys)
    expect(expected.text).toBe('third')
    expect(replayPromptHistory(sent, null, keys, '', 0)!.text).toBe(expected.text)
  })

  it('walks back to the draft past the newest entry', () => {
    const step = replayPromptHistory(sent, null, ['older', 'newer'], 'draft', 'draft'.length)!
    expect(step).toEqual({ cursor: null, text: 'draft', pastes: undefined, writes: true })
  })

  it('keeps the paste blocks from the last write when replay ends on the starting text', () => {
    const items: PromptHistoryItem[] = [
      { text: legacyPasteToken, id: 'old', pastes: [olderPaste] },
      { text: 'between', id: 'middle' },
      { text: legacyPasteToken, id: 'new', pastes: [newerPaste] },
    ]
    const newest = stepPromptHistory(items, null, 'older', '', [])!
    const step = replayPromptHistory(items, newest.cursor, ['older', 'older'], legacyPasteToken, legacyPasteToken.length, [newerPaste])!

    expect(step.cursor?.id).toBe('old')
    expect(step.text).toBe(legacyPasteToken)
    expect(step.pastes).toEqual([olderPaste])
    expect(step.writes).toBe(true)
  })

  it('marks no write when replay stays on an equal oldest entry', () => {
    const items: PromptHistoryItem[] = [{ text: legacyPasteToken, id: 'old', pastes: [olderPaste] }]
    const oldest = stepPromptHistory(items, null, 'older', '', [])!
    const step = replayPromptHistory(items, oldest.cursor, ['older'], legacyPasteToken, 0, [olderPaste])!

    expect(step.cursor?.id).toBe('old')
    expect(step.pastes).toEqual([olderPaste])
    expect(step.writes).toBe(false)
  })

  it('stops where ↑ would move the caret inside a recalled multi-line prompt', () => {
    const multi = hist('first', 'line 1\nline 2')
    expect(replayPromptHistory(multi, null, ['older', 'older'], '', 0)!.text).toBe('line 1\nline 2')
  })

  it("keeps the caret's line after ↑ on the oldest multi-line prompt", () => {
    const items = hist('line 1\nline 2', 'newer')
    const { cursor: oldest, text } = walk(items, '', ['older', 'older'])
    expect(text).toBe('line 1\nline 2')
    // ↑ on the oldest entry leaves the text and the caret (line 1), so ↓ moves the caret.
    expect(replayPromptHistory(items, oldest, ['older', 'newer'], text, 0)!.text).toBe('line 1\nline 2')
  })

  it('steps nothing on an empty list', () => {
    expect(replayPromptHistory([], null, ['older'], '', 0)).toBeNull()
  })
})

describe('promptHistoryAtOldest', () => {
  it('is true only for an ↑ that finds no older entry', () => {
    const sent = hist('first', 'second')
    expect(promptHistoryAtOldest([], null)).toBe(true)
    expect(promptHistoryAtOldest(sent, null)).toBe(false)
    const { cursor: newest } = walk(sent, '', ['older'])
    expect(promptHistoryAtOldest(sent, newest)).toBe(false)
    const { cursor: oldest } = walk(sent, '', ['older', 'older'])
    expect(promptHistoryAtOldest(sent, oldest)).toBe(true)
  })
})

describe('stepPromptHistory', () => {
  const sent = hist('first', 'second', 'third')

  it('walks newest to oldest, stops at the oldest, and walks back to the draft', () => {
    const { shown, cursor } = walk(sent, 'draft', ['older', 'older', 'older', 'older', 'newer', 'newer', 'newer'])
    expect(shown).toEqual(['third', 'second', 'first', 'first', 'second', 'third', 'draft'])
    expect(cursor).toBeNull()
  })

  it('does not treat ↓ as a history step while not browsing', () => {
    expect(stepPromptHistory(sent, null, 'newer', 'draft')).toBeNull()
  })

  it('does nothing on an empty history', () => {
    expect(stepPromptHistory([], null, 'older', '')).toBeNull()
  })

  it('keeps its entry when older history is loaded in front mid-browse', () => {
    const first = stepPromptHistory(sent, null, 'older', '')!
    const second = stepPromptHistory(sent, first.cursor, 'older', first.text)!
    expect(second.text).toBe('second')
    const grown = [...hist('zero-a', 'zero-b'), ...sent]
    expect(stepPromptHistory(grown, second.cursor, 'older', second.text)!.text).toBe('first')
    expect(stepPromptHistory(grown, second.cursor, 'newer', second.text)!.text).toBe('third')
  })

  it('keeps its entry when a new prompt is appended mid-browse', () => {
    const first = stepPromptHistory(sent, null, 'older', '')!
    const second = stepPromptHistory(sent, first.cursor, 'older', first.text)!
    const grown = [...sent, ...hist('queued and sent')]
    expect(stepPromptHistory(grown, second.cursor, 'older', second.text)!.text).toBe('first')
    expect(stepPromptHistory(grown, second.cursor, 'newer', second.text)!.text).toBe('third')
  })

  it('follows the id when an optimistic entry is replaced by the server copy', () => {
    const before: PromptHistoryItem[] = [{ text: 'a', id: 's1' }, { text: 'b', id: 's2' }, { text: 'c', id: 's3' }]
    const up1 = stepPromptHistory(before, null, 'older', '')!
    const up2 = stepPromptHistory(before, up1.cursor, 'older', up1.text)!
    expect(up2.cursor!.id).toBe('s2')
    // Same ids, one older row loaded in front, and the text of "b" differs on
    // the server copy: the id still finds it.
    const after: PromptHistoryItem[] = [{ text: 'z', id: 's0' }, { text: 'a', id: 's1' }, { text: 'b (server)', id: 's2' }, { text: 'c', id: 's3' }]
    expect(stepPromptHistory(after, up2.cursor, 'older', up2.text)!.text).toBe('a')
    expect(stepPromptHistory(after, up2.cursor, 'newer', up2.text)!.text).toBe('c')
  })

  it('walks a whole run of rows sharing one id, then back through each to the draft', () => {
    // A slot rehydration stamps one timestamp onto every queued row it restores,
    // so `ts:` ids collide across a run of prompts.
    const items = sameId('ts:7', 'p1', 'p2', 'p3')
    const { shown, cursor } = walk(items, 'draft', ['older', 'older', 'older', 'newer', 'newer', 'newer'])
    expect(shown).toEqual(['p3', 'p2', 'p1', 'p2', 'p3', 'draft'])
    expect(cursor).toBeNull()
  })

  it('keeps its entry when a row with the same id is appended mid-browse', () => {
    const items = sameId('ts:7', 'p1', 'p2', 'p3')
    const up1 = stepPromptHistory(items, null, 'older', '')!
    const up2 = stepPromptHistory(items, up1.cursor, 'older', up1.text)!
    expect(up2.text).toBe('p2')
    const grown = sameId('ts:7', 'p1', 'p2', 'p3', 'p4')
    expect(stepPromptHistory(grown, up2.cursor, 'older', up2.text)!.text).toBe('p1')
    expect(stepPromptHistory(grown, up2.cursor, 'newer', up2.text)!.text).toBe('p3')
  })

  it('keeps its entry among duplicated texts sharing an id when a row is appended to the run', () => {
    // Drained queue rows share one `ts:` id; with a repeated text the text
    // shortcut cannot decide, so the position among the id's rows must not
    // move when another row joins the run at its newest end.
    const items = sameId('ts:7', 'continue', 'check the logs', 'continue')
    const up1 = stepPromptHistory(items, null, 'older', '')!
    const up2 = stepPromptHistory(items, up1.cursor, 'older', up1.text)!
    const up3 = stepPromptHistory(items, up2.cursor, 'older', up2.text)!
    expect([up1.text, up2.text, up3.text]).toEqual(['continue', 'check the logs', 'continue'])
    const grown = sameId('ts:7', 'continue', 'check the logs', 'continue', 'deploy')
    const down1 = stepPromptHistory(grown, up3.cursor, 'newer', up3.text)!
    expect(down1.text).toBe('check the logs')
    const down2 = stepPromptHistory(grown, down1.cursor, 'newer', down1.text)!
    expect(down2.text).toBe('continue')
    expect(stepPromptHistory(grown, down2.cursor, 'newer', down2.text)!.text).toBe('deploy')
  })

  it('follows a row sharing an id by its position among them when its text is rewritten', () => {
    const items = sameId('ts:7', 'a', 'b', 'c')
    const up1 = stepPromptHistory(items, null, 'older', '')!
    const up2 = stepPromptHistory(items, up1.cursor, 'older', up1.text)!
    expect(up2.text).toBe('b')
    const rewritten = sameId('ts:7', 'a', 'b (server)', 'c')
    expect(stepPromptHistory(rewritten, up2.cursor, 'older', up2.text)!.text).toBe('a')
    expect(stepPromptHistory(rewritten, up2.cursor, 'newer', up2.text)!.text).toBe('c')
  })

  it('tells identical non-adjacent prompts apart by their position among equals', () => {
    const items = hist('same', 'other', 'same')
    const { shown, cursor } = walk(items, '', ['older', 'older', 'older'])
    expect(shown).toEqual(['same', 'other', 'same'])
    expect(stepPromptHistory(items, cursor, 'newer', 'same')!.text).toBe('other')
    // Loading older rows in front does not move it onto the newer "same".
    const grown = [...hist('same', 'x'), ...items]
    expect(stepPromptHistory(grown, cursor, 'older', 'same')!.text).toBe('x')
    expect(stepPromptHistory(grown, cursor, 'newer', 'same')!.text).toBe('other')
  })

  it('falls back to the distance from the newest entry when its entry is gone', () => {
    const up1 = stepPromptHistory(sent, null, 'older', '')!
    const up2 = stepPromptHistory(sent, up1.cursor, 'older', up1.text)!
    expect(stepPromptHistory(hist('p', 'q', 'r', 's'), up2.cursor, 'older', up2.text)!.text).toBe('q')
    expect(stepPromptHistory(hist('p', 'q', 'r', 's'), up2.cursor, 'newer', up2.text)!.text).toBe('s')
    expect(stepPromptHistory(hist('only'), up2.cursor, 'older', up2.text)!.text).toBe('only')
  })

  it('keeps the saved draft restorable across list changes while browsing', () => {
    const up1 = stepPromptHistory(sent, null, 'older', 'my draft')!
    const grown = [...hist('older-row'), ...sent, ...hist('newer-row')]
    const down1 = stepPromptHistory(grown, up1.cursor, 'newer', up1.text)!
    expect(down1.text).toBe('newer-row')
    const down2 = stepPromptHistory(grown, down1.cursor, 'newer', down1.text)!
    expect(down2).toEqual({ cursor: null, text: 'my draft' })
  })

  it('hands the saved draft back with its paste blocks past the newest', () => {
    // The keyboard now starts browsing only from an empty composer, so this
    // restore path is reached here, not from a ↑ over a non-empty draft.
    const block = { id: 'paste-1', seq: 1, lines: 4, content: 'a\nb\nc\nd' }
    const up = stepPromptHistory(sent, null, 'older', 'draft', [block])!
    const down = stepPromptHistory(sent, up.cursor, 'newer', up.text)!
    expect(down).toEqual({ cursor: null, text: 'draft', pastes: [block] })
  })
})

describe('livePromptHistoryCursor', () => {
  it('ends browsing once the composer text no longer equals the recalled entry', () => {
    const up = stepPromptHistory(hist('first', 'second'), null, 'older', 'draft')!
    expect(livePromptHistoryCursor(up.cursor, 'second')).toBe(up.cursor)
    expect(livePromptHistoryCursor(up.cursor, 'second, edited')).toBeNull()
    expect(livePromptHistoryCursor(up.cursor, '')).toBeNull()
  })

  it('makes ↓ after an edit a native caret move, not a history step', () => {
    const up = stepPromptHistory(hist('first', 'second'), null, 'older', '')!
    const edited = 'second!'
    expect(stepPromptHistory(hist('first', 'second'), livePromptHistoryCursor(up.cursor, edited), 'newer', edited)).toBeNull()
  })
})

describe('promptHistoryFromMessages', () => {
  it('keeps user prompts oldest first with their ids, collapsing consecutive duplicates', () => {
    const messages: ChatMessage[] = [
      user('hi', { sendId: 'a' }),
      { role: 'assistant', content: 'hello', cls: '' },
      user('again', { sendId: 'b' }),
      user('again', { sendId: 'c' }),
      user('again', { mid: 'm1' }),
      user('elsewhere', { mid: 'm2' }),
      user('plain'),
      user(''),
      { role: 'queued', content: 'not yet', cls: '' },
    ]
    expect(promptHistoryFromMessages(messages)).toEqual([
      { text: 'hi', id: 'a' },
      { text: 'again', id: 'b' },
      { text: 'elsewhere', id: 'm2' },
      { text: 'plain' },
    ])
  })

  it('prefers the client send id over the server id, and rawText over content', () => {
    expect(promptHistoryFromMessages([{ ...user('shown', { sendId: 's', mid: 'm' }), rawText: 'typed' }]))
      .toEqual([{ text: 'typed', id: 's' }])
  })

  it('keeps a ts-only duplicate anchored when the same prompt is appended', () => {
    const messages: ChatMessage[] = [
      { ...user('same'), ts: '1' },
      { ...user('older neighbour'), ts: '2' },
      { ...user('same'), ts: '3' },
      { ...user('newer neighbour'), ts: '4' },
    ]
    const history = promptHistoryFromMessages(messages)
    const newest = stepPromptHistory(history, null, 'older', 'draft')!
    const recalled = stepPromptHistory(history, newest.cursor, 'older', newest.text)!
    expect(recalled.text).toBe('same')

    const grown = promptHistoryFromMessages([...messages, { ...user('same'), ts: '5' }])
    expect(stepPromptHistory(grown, recalled.cursor, 'older', recalled.text)!.text).toBe('older neighbour')
    expect(stepPromptHistory(grown, recalled.cursor, 'newer', recalled.text)!.text).toBe('newer neighbour')
  })

  it('keeps a timestamp-less row anchored on its reducer-minted clientTs', () => {
    // A linked-channel prompt arrives without `ts`, so the reducer gives it a
    // `meta.clientTs`. Without that id a later identical prompt relocates recall.
    const messages: ChatMessage[] = [
      user('same', { clientTs: 'msg-a' }),
      user('older neighbour', { clientTs: 'msg-b' }),
      user('same', { clientTs: 'msg-c' }),
      user('newer neighbour', { clientTs: 'msg-d' }),
    ]
    const history = promptHistoryFromMessages(messages)
    expect(history[2]).toEqual({ text: 'same', id: 'msg-c' })
    const newest = stepPromptHistory(history, null, 'older', 'draft')!
    const recalled = stepPromptHistory(history, newest.cursor, 'older', newest.text)!
    expect(recalled.text).toBe('same')

    const grown = promptHistoryFromMessages([...messages, user('same', { clientTs: 'msg-e' })])
    expect(stepPromptHistory(grown, recalled.cursor, 'older', recalled.text)!.text).toBe('older neighbour')
    expect(stepPromptHistory(grown, recalled.cursor, 'newer', recalled.text)!.text).toBe('newer neighbour')
  })

  it('ranks clientTs after sendId and before mid, and keeps the ts form when clientTs copies ts', () => {
    expect(promptHistoryFromMessages([user('a', { sendId: 's', clientTs: 'msg-x', mid: 'm' })])).toEqual([{ text: 'a', id: 's' }])
    expect(promptHistoryFromMessages([user('a', { clientTs: 'msg-x', mid: 'm' })])).toEqual([{ text: 'a', id: 'msg-x' }])
    expect(promptHistoryFromMessages([{ ...user('a', { clientTs: '7' }), ts: '7' }])).toEqual([{ text: 'a', id: 'ts:7' }])
  })
})

describe('samePromptHistory', () => {
  it('compares text and id element-wise', () => {
    expect(samePromptHistory([{ text: 'a', id: '1' }], [{ text: 'a', id: '1' }])).toBe(true)
    expect(samePromptHistory([{ text: 'a', id: '1' }], [{ text: 'a', id: '2' }])).toBe(false)
    expect(samePromptHistory(hist('a'), [{ text: 'a' }])).toBe(true)
    expect(samePromptHistory(hist('a'), hist('a', 'b'))).toBe(false)
  })
})

describe('promptHistoryWithAttempts', () => {
  const attempt = (text: string, sendId: string) => ({ text, sendId })

  it('adds a submitted prompt no row carries at the newest end, so the first ↑ returns it', () => {
    const items = promptHistoryWithAttempts([user('earlier', { mid: 'm1' })], [attempt('lost', 's-lost')])
    expect(items).toEqual([{ text: 'earlier', id: 'm1' }, { text: 'lost', id: 's-lost' }])
    expect(walk(items, '', ['older', 'older']).shown).toEqual(['lost', 'earlier'])
  })

  it('skips a prompt whose sendId is on a row, even when the row is spelled differently', () => {
    const rows = [user('expanded [attached_file 1] /tmp/a.png', { sendId: 's1', mid: 'm1' }), user('later', { mid: 'm2' })]
    expect(promptHistoryWithAttempts(rows, [attempt('typed', 's1')])).toEqual([
      { text: 'expanded [attached_file 1] /tmp/a.png', id: 's1' }, { text: 'later', id: 'm2' },
    ])
  })

  it('counts a queued row carrying the sendId as present', () => {
    const rows: ChatMessage[] = [{ role: 'queued', content: 'waiting', cls: 'msg msg-queued', meta: { queueId: 'q1', sendId: 's1' } }]
    expect(promptHistoryWithAttempts(rows, [attempt('waiting', 's1')])).toEqual([])
  })

  it('collapses a lost prompt equal to the newest entry', () => {
    expect(promptHistoryWithAttempts([user('same', { mid: 'm1' })], [attempt('same', 's1')])).toEqual([{ text: 'same', id: 'm1' }])
    expect(promptHistoryWithAttempts([], [attempt('a', 's1'), attempt('a', 's2'), attempt('b', 's3')]))
      .toEqual([{ text: 'a', id: 's1' }, { text: 'b', id: 's3' }])
  })

  it('drops a lost prompt once a later send is on a row, so ↑ returns the last prompt', () => {
    // A was lost; the user then sent B (or recalled and resent A), which landed.
    const rows = [user('earlier', { mid: 'm1' }), user('B', { sendId: 's-b' })]
    const items = promptHistoryWithAttempts(rows, [attempt('A', 's-a'), attempt('B', 's-b')])
    expect(items).toEqual([{ text: 'earlier', id: 'm1' }, { text: 'B', id: 's-b' }])
    expect(walk(items, '', ['older']).shown).toEqual(['B'])
  })

  it('does not bring back a delivered prompt whose row is above the loaded window', () => {
    // Only the newest send's row is loaded; the two older ones paged out.
    const rows = [user('third', { sendId: 's3' })]
    expect(promptHistoryWithAttempts(rows, [attempt('first', 's1'), attempt('second', 's2'), attempt('third', 's3')]))
      .toEqual([{ text: 'third', id: 's3' }])
  })

  it('returns the transcript list unchanged with no attempts', () => {
    const rows = [user('a', { mid: 'm1' })]
    expect(promptHistoryWithAttempts(rows, [])).toEqual(promptHistoryFromMessages(rows))
  })
})

describe('withPromptTail', () => {
  /** The composer's list for loaded `rows` and the server's `tail`. */
  function merged(tail: PromptHistoryItem[], rows: ChatMessage[]): PromptHistoryItem[] {
    return withPromptTail(tail, promptHistoryFromMessages(rows), promptHistoryWithAttempts(rows, []))
  }

  const agent: ChatMessage = { role: 'assistant', content: 'step', cls: 'msg msg-a' }
  const tail: PromptHistoryItem[] = [{ text: 'one', id: 'm1' }, { text: 'two', id: 'm2' }, { text: 'three', id: 'm3' }]

  it('recalls the server prompts when no user row is loaded', () => {
    const items = merged(tail, [agent, agent])
    expect(items).toEqual(tail)
    expect(walk(items, '', ['older', 'older']).shown).toEqual(['three', 'two'])
  })

  it('lists a prompt on a loaded row once', () => {
    const rows = [user('two', { mid: 'm2' }), agent, user('three', { mid: 'm3' }), user('four', { mid: 'm4' })]
    expect(merged(tail, rows)).toEqual([...tail, { text: 'four', id: 'm4' }])
  })

  it('keeps the recalled entry when an older page loads the rows it came from', () => {
    const newest = [agent, user('four', { mid: 'm4' })]
    const withFour = [...tail, { text: 'four', id: 'm4' }]
    const before = merged(withFour, newest)
    const up1 = stepPromptHistory(before, null, 'older', '')!
    const up2 = stepPromptHistory(before, up1.cursor, 'older', up1.text)!
    expect(up2.text).toBe('three')
    const after = merged(withFour, [user('two', { mid: 'm2' }), user('three', { mid: 'm3' }), ...newest])
    expect(samePromptHistory(before, after)).toBe(true)
    expect(stepPromptHistory(after, up2.cursor, 'older', up2.text)!.text).toBe('two')
    expect(stepPromptHistory(after, up2.cursor, 'newer', up2.text)!.text).toBe('four')
  })

  it('keeps the loaded list when the server read has nothing', () => {
    const rows = [user('four', { mid: 'm4' })]
    const history = promptHistoryWithAttempts(rows, [])
    expect(withPromptTail([], promptHistoryFromMessages(rows), history)).toBe(history)
  })

  it('keeps the loaded list when the loaded rows hold more prompts than the server read', () => {
    const rows = Array.from({ length: 25 }, (_, i) => user(`p${i}`, { mid: `m${i}` }))
    const server = promptHistoryFromMessages(rows).slice(5)
    expect(merged(server, rows)).toEqual(promptHistoryFromMessages(rows))
  })

  it('keeps the loaded list when the oldest loaded prompt repeats a newer one beyond the server read', () => {
    const rows = Array.from({ length: 25 }, (_, i) => user(i === 0 || i === 10 ? 'continue' : `p${i}`, { mid: `m${i}` }))
    const server = promptHistoryFromMessages(rows).slice(5)
    expect(merged(server, rows)).toEqual(promptHistoryFromMessages(rows))
  })

  it('finds the oldest loaded prompt by text when the server entries carry no id', () => {
    const rows = [user('two', { mid: 'm2' }), user('three', { mid: 'm3' })]
    expect(merged(hist('one', 'two', 'three'), rows)).toEqual([
      { text: 'one' }, { text: 'two', id: 'm2' }, { text: 'three', id: 'm3' },
    ])
  })

  it('lists a prompt once when its loaded row carries a clientTs and the server entry its mid', () => {
    const rows = [user('three', { clientTs: 'c3' }), agent]
    expect(merged(tail, rows)).toEqual([...tail.slice(0, 2), { text: 'three', id: 'c3' }])
  })

  it('lists a re-stamped prompt once when a newer loaded row is on the server read by id', () => {
    const server = [...tail, { text: 'four', id: 'm4' }]
    const rows = [user('three', { clientTs: 'c3' }), user('four', { mid: 'm4' })]
    expect(merged(server, rows)).toEqual([...tail.slice(0, 2), { text: 'three', id: 'c3' }, { text: 'four', id: 'm4' }])
  })

  it('matches a newly sent prompt by text only against the newest server entry', () => {
    // `two` was sent again after the read: the old `two` and `three` stay.
    expect(merged(tail, [agent, user('two', { sendId: 's9' })])).toEqual([...tail, { text: 'two', id: 's9' }])
  })

  it('keeps the server prompts when the first loaded prompt is one sent after the read', () => {
    expect(merged(tail, [agent])).toEqual(tail)
    expect(merged(tail, [agent, user('new')])).toEqual([...tail, { text: 'new' }])
  })

  it('keeps every server prompt newer than an older one a new send repeats', () => {
    const server = [{ text: 'continue', id: 'm1' }, ...tail.slice(1)]
    // Not collapsed: the new `continue` follows `three`, not the old `continue`.
    expect(merged(server, [agent, user('continue', { sendId: 's9' })])).toEqual([
      ...server, { text: 'continue', id: 's9' },
    ])
  })

  it('lists re-stamped prompts once when they follow a loaded row the server read holds by id', () => {
    const server: PromptHistoryItem[] = [
      ...Array.from({ length: 18 }, (_, i) => ({ text: `t${i + 1}`, id: `m${i + 1}` })),
      { text: 'x', id: 'mx' }, { text: 'y', id: 'my' },
    ]
    const rows = [
      user('t17', { mid: 'm17' }), user('t18', { mid: 'm18' }), user('x', { clientTs: 'cx' }), user('y', { clientTs: 'cy' }),
    ]
    expect(merged(server, rows).map(item => item.text)).toEqual(server.map(item => item.text))
  })

  it('keeps the loaded list when the loaded rows reach further back and the newest is re-stamped', () => {
    const rows = Array.from({ length: 25 }, (_, i) => user(`p${i}`, i === 24 ? { clientTs: 'c24' } : { mid: `m${i}` }))
    const server = Array.from({ length: 20 }, (_, i) => ({ text: `p${i + 5}`, id: `m${i + 5}` }))
    expect(merged(server, rows)).toEqual(promptHistoryFromMessages(rows))
  })

  it('keeps the server order ahead of attempts that never reached a row', () => {
    const attempts = [
      { text: 'one', sendId: 'm1' }, { text: 'lost', sendId: 's9' }, { text: 'three', sendId: 'm3' },
    ]
    const rows = [agent]
    const items = withPromptTail(tail, promptHistoryFromMessages(rows), promptHistoryWithAttempts(rows, attempts))
    expect(items).toEqual([...tail, { text: 'lost', id: 's9' }])
  })
})

describe('promptHistoryFromMessages ids (shared fixture)', () => {
  /** The backend half of the pin: `prompt_id` in
   *  `src/kiro_crew/dashboard/chat_history_prompts.py`, tested by
   *  `test/test_slot_history_prompts.py`, reads the same file. */
  const FIXTURE = path.resolve(__dirname, '../../../test/fixtures/prompt_history_ids.json')
  type Case = { name: string; ts?: string; meta: Record<string, unknown>; id: string | null }
  const cases: Case[] = JSON.parse(readFileSync(FIXTURE, 'utf8')).cases
  for (const c of cases) {
    it(c.name, () => {
      const row: ChatMessage = { role: 'user', content: 'hi', cls: 'msg msg-u', meta: c.meta, ...(c.ts ? { ts: c.ts } : {}) }
      expect(promptHistoryFromMessages([row])[0].id ?? null).toBe(c.id)
    })
  }
})
