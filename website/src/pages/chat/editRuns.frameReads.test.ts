/**
 * A streamed frame replaces only the newest message (and the array). The
 * edit-run index must not read the text and the edit payload of the settled
 * rows again on that frame, and it must come out the same.
 */
import { describe, it, expect } from 'vitest'
import { selectEditRuns, type EditRunIndex } from './editRuns'
import type { ChatMessage, ToolActivity } from '../../types'

const reads = { content: 0, input: 0 }

const diff = (file: string) => `--- a/${file}\n+++ b/${file}\n@@ -1,3 +1,3 @@\n a\n-b\n+c\n d\n`.repeat(4)

/** A row whose `content` and `meta.input` getters count each read. */
function row(role: string, text: string, i: number, input?: string, settled = true): ChatMessage {
  const meta: Record<string, unknown> = { mid: `m${i}` }
  if (input !== undefined) {
    meta.tool_call_id = `tc${i}`
    meta.kind = 'edit'
    Object.defineProperty(meta, 'input', { enumerable: true, get() { if (settled) reads.input++; return input } })
  }
  const m = { role, cls: '', ts: `t${String(i).padStart(7, '0')}`, meta } as unknown as ChatMessage
  Object.defineProperty(m, 'content', { enumerable: true, get() { if (settled) reads.content++; return text } })
  return m
}

// Each turn: a question, two edits of one file (a run of two), a reply.
function settledRows(n: number): ChatMessage[] {
  const out: ChatMessage[] = []
  for (let i = 0; out.length < n - 1; i++) {
    if (i % 4 === 0) out.push(row('user', `Question ${i}`, i))
    else if (i % 4 === 3) out.push(row('assistant', 'A reply with some prose. '.repeat(20), i))
    else out.push(row('tool', `Tool: Edit f${i - (i % 4)}.ts`, i, diff(`f${i - (i % 4)}.ts`)))
  }
  return out
}

const shapeOf = (index: EditRunIndex) => ({
  leads: [...index.membersByLead.keys()],
  members: [...index.membersByLead.values()].flat(),
  followers: [...index.followers],
})

const FRAMES = 60

describe('edit-run index on a streamed frame', () => {
  it.each([50, 500, 2000])('%i loaded rows read no settled row again', (n) => {
    const settled = settledRows(n)
    const toolLog: ToolActivity[] = []
    const frame = (f: number) => [...settled, row('streaming', `Streaming ${'x'.repeat(f + 1)}`, 9_000_000, undefined, false)]
    const first = shapeOf(selectEditRuns(frame(0), toolLog))
    expect(first.leads.length).toBeGreaterThan(0)
    reads.content = 0
    reads.input = 0
    let last = first
    for (let f = 1; f <= FRAMES; f++) last = shapeOf(selectEditRuns(frame(f), toolLog))
    const perFrame = { rows: n, content: reads.content / FRAMES, input: reads.input / FRAMES }
    // The same rows, by identity: comparing them field by field would read the counted getters.
    const same = (a: ChatMessage[], b: ChatMessage[]) => a.length === b.length && a.every((m, i) => m === b[i])
    expect(same(last.leads, first.leads) && same(last.members, first.members) && same(last.followers, first.followers)).toBe(true)
    expect(perFrame).toEqual({ rows: n, content: 0, input: 0 })
  })

  it('reads a row the store replaced again', () => {
    const settled = settledRows(50)
    const toolLog: ToolActivity[] = []
    const lead = settled[1]
    const members = selectEditRuns([...settled], toolLog).membersByLead.get(lead)
    expect(members?.length === 2 && members[0] === settled[1] && members[1] === settled[2]).toBe(true)
    // The follower's replacement edits another file, so the run it closed is gone.
    const replaced = [...settled]
    replaced[2] = row('tool', 'Tool: Edit other.ts', 2, diff('other.ts'))
    reads.content = 0
    reads.input = 0
    const index = selectEditRuns(replaced, toolLog)
    expect(index.membersByLead.has(lead)).toBe(false)
    expect(index.followers.has(replaced[2])).toBe(false)
    // Only the replacement is read, once; the settled rows are not.
    expect(reads).toEqual({ content: 1, input: 1 })
  })
})
