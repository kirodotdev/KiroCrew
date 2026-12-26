/**
 * `drawFromItems`: which finished rows take their drawn content from the chat's
 * Crew API items, and that every other row, the row count and the order stay as
 * the `/api` page has them.
 */
import { describe, it, expect } from 'vitest'
import { drawFromItems } from '../store/chatSlice'
import type { CrewChatItem } from '../api/chatCrewApi'
import type { ChatMessage } from '../types'

const T = (s: number) => `2026-12-17T00:00:${String(s).padStart(2, '0')}Z`

const row = (role: string, content: string, ts: string | undefined, meta: Record<string, unknown>): ChatMessage =>
  ({ role, content, cls: '', ...(ts === undefined ? {} : { ts }), meta })

/** A finished turn: the question, a call over three rows plus its approval, a reply. */
const turn = (): ChatMessage[] => [
  row('user', 'list files', T(0), { mid: 'u1' }),
  row('tool', 'Tool: shell', T(1), { mid: 't1', tool_call_id: 'c1', tool_name: 'shell', input: 'ls' }),
  row('tool', 'Tool: shell', T(2), { mid: 't2', tool_call_id: 'c1', input: 'ls -la' }),
  row('tool', 'Tool: shell', T(3), { mid: 't3', tool_call_id: 'c1', output: 'a.txt' }),
  row('tool', 'Approved: shell', T(3), { mid: 't4', tool_call_id: 'c1', input: 'ls -la' }),
  {
    ...row('assistant', 'one file', T(4), { mid: 'a1', redactions: [{ id: 'r1' }] }),
    variants: [{ content: 'a single file', ts: T(4) }, { content: 'one file', ts: T(4) }],
    variant_idx: 1,
  },
]

const message = (role: string, text: string, ts: string | null): CrewChatItem =>
  ({ type: 'message', role, content: [{ text }], crew: { ts } })

const call = (over: Partial<CrewChatItem> = {}, ts: string | null = T(1), id: string | null = 'c1'): CrewChatItem => ({
  type: 'mcp_call', server_label: 'builtin', name: 'shell', arguments: 'ls -la', output: 'a.txt', error: null,
  crew: { ts, tool_call_id: id }, ...over,
})

/** The items the server writes for {@link turn}. */
const items = (): CrewChatItem[] => [message('user', 'list files', T(0)), call(), message('assistant', 'one file', T(4))]

const mids = (rows: readonly ChatMessage[]) => rows.map(r => r.meta?.mid)

/** Every case: same length, same order, and every row not named in `changed` is
 *  the same object. */
function expectFrame(input: readonly ChatMessage[], out: readonly ChatMessage[], changed: number[] = []) {
  expect(mids(out)).toEqual(mids(input))
  input.forEach((r, i) => { if (!changed.includes(i)) expect(out[i]).toBe(r) })
}

describe('drawFromItems', () => {
  it('items equal to the rows keep every row object', () => {
    const rows = turn()
    expectFrame(rows, drawFromItems(rows, items(), false))
  })

  it('a reply whose text differs draws the item text and keeps every other field', () => {
    const rows = turn()
    const out = drawFromItems(rows, [call(), message('assistant', 'one file [REDACTED]', T(4))], false)
    expect(out[5].content).toBe('one file [REDACTED]')
    expect(out[5].meta).toBe(rows[5].meta)
    expect(out[5].ts).toBe(rows[5].ts)
    expect(out[5].variants).toBe(rows[5].variants)
    expect(out[5].variant_idx).toBe(1)
    expectFrame(rows, out, [5])
  })

  it('a text /api sent redacted is never drawn less redacted from the item', () => {
    // The owner's redaction setting changed between the two reads.
    const rows = turn()
    rows[5] = { ...rows[5], content: 'the key is [REDACTED: credential]' }
    rows[3] = { ...rows[3], meta: { ...rows[3].meta, output: '[REDACTED: credential]' } }
    const out = drawFromItems(rows, [call({ output: 'ghp_raw' }), message('assistant', 'the key is ghp_raw', T(4))], false)
    expect(out[5].content).toBe('the key is [REDACTED: credential]')
    expect(out[3].meta?.output).toBe('[REDACTED: credential]')
    expectFrame(rows, out)
  })

  it('a reply with blocked-link records keeps the /api text its records were made from', () => {
    const rows = turn()
    rows[5] = { ...rows[5], content: 'see https://x.example/a?k=v1', meta: { ...rows[5].meta, link_blocks: [{ url: 'https://x.example/a?k=v1' }] } }
    const out = drawFromItems(rows, [call(), message('assistant', 'see https://x.example/a?k=[REDACTED: credential]', T(4))], false)
    expectFrame(rows, out)
  })

  it('a user row keeps its /api text even when the item differs', () => {
    const rows = turn()
    expectFrame(rows, drawFromItems(rows, [message('user', 'list [REDACTED]', T(0)), ...items().slice(1)], false))
  })

  it('a call takes input and output on the rows they came from, name only where the row had it', () => {
    const rows = turn()
    const out = drawFromItems(rows, [call({ name: 'shell2', server_label: 'srv', arguments: 'ls -l X', output: 'X.txt' })], false)
    expect(out[1].meta).toEqual({ ...rows[1].meta, tool_name: 'shell2' })
    expect(out[1].meta).not.toHaveProperty('mcp_server')
    expect(out[2].meta).toEqual({ ...rows[2].meta, input: 'ls -l X' })
    expect(out[3].meta).toEqual({ ...rows[3].meta, output: 'X.txt' })
    // The approval row is never drawn from an item.
    expectFrame(rows, out, [1, 2, 3])
  })

  it('an opening row with no tool_name gets none from the item', () => {
    const rows = turn()
    const { tool_name: _dropped, ...rest } = rows[1].meta as Record<string, unknown>
    rows[1] = { ...rows[1], meta: rest }
    expectFrame(rows, drawFromItems(rows, [call({ name: 'shell' })], false))
  })

  it('an mcp_server the row has takes the item server_label', () => {
    const rows = turn()
    rows[1] = { ...rows[1], meta: { ...rows[1].meta, mcp_server: 'git' } }
    const out = drawFromItems(rows, [call({ server_label: 'git-x' })], false)
    expect(out[1].meta?.mcp_server).toBe('git-x')
    expectFrame(rows, out, [1])
  })

  it.each([['Refused:', 'Refused: shell — denied'], ['\u{1F6AB}', '\u{1F6AB} shell — denied']])(
    'a refused row (%s lead) takes the item reason and keeps its lead', (lead, content) => {
      const rows = turn()
      rows.splice(4, 1, row('tool', content, T(3), { mid: 't4', tool_call_id: 'c1' }))
      const out = drawFromItems(rows, [call({ error: 'shell — [REDACTED]' })], false)
      expect(out[4].content).toBe(`${lead} shell — [REDACTED]`)
      expectFrame(rows, out, [4])
    },
  )

  it('a refused row with no call id keeps /api', () => {
    const rows = [row('user', 'go', T(0), { mid: 'u1' }), row('tool', 'Refused: shell — no', T(1), { mid: 'r1' })]
    expectFrame(rows, drawFromItems(rows, [call({ error: 'shell — x' }, T(1), null)], false))
  })

  it('a refused call that opens the call takes its reason and arguments', () => {
    const rows = [
      row('user', 'go', T(0), { mid: 'u1' }),
      row('tool', 'Refused: shell — no', T(1), { mid: 'r1', tool_call_id: 'c9', input: 'rm' }),
    ]
    const out = drawFromItems(rows, [call({ arguments: 'rm X', error: 'shell — X', output: null }, T(1), 'c9')], false)
    expect(out[1].content).toBe('Refused: shell — X')
    expect(out[1].meta?.input).toBe('rm X')
    expectFrame(rows, out, [1])
  })

  it('two replies with the same ts keep /api; so does an item tie', () => {
    const rows = [...turn(), row('assistant', 'more', T(4), { mid: 'a2' })]
    expectFrame(rows, drawFromItems(rows, [call(), message('assistant', 'X', T(4))], false))
    const one = turn()
    expectFrame(one, drawFromItems(one, [call(), message('assistant', 'X', T(4)), message('assistant', 'Y', T(4))], false))
  })

  it('a row with no ts, and an item with crew.ts null, keep /api', () => {
    const rows = turn()
    rows[5] = { ...rows[5] }
    delete rows[5].ts
    expectFrame(rows, drawFromItems(rows, [call(), message('assistant', 'X', null)], false))
    const other = turn()
    expectFrame(other, drawFromItems(other, [call({ arguments: 'X' }, null), message('assistant', 'one file', null)], false))
  })

  it('a call id reused in a later turn: each call takes its own item', () => {
    const rows = [
      ...turn(),
      row('user', 'again', T(10), { mid: 'u2' }),
      row('tool', 'Tool: shell', T(11), { mid: 't9', tool_call_id: 'c1', tool_name: 'shell', input: 'pwd', output: '/' }),
    ]
    const out = drawFromItems(rows, [call({ arguments: 'A', output: 'B' }), call({ arguments: 'C', output: 'D' }, T(11))], false)
    expect(out[2].meta?.input).toBe('A')
    expect(out[3].meta?.output).toBe('B')
    expect(out[7].meta?.input).toBe('C')
    expect(out[7].meta?.output).toBe('D')
    expectFrame(rows, out, [2, 3, 7])
  })

  it('a later call with the same id and no item keeps the earlier call on /api', () => {
    const rows = [
      ...turn(),
      row('user', 'again', T(10), { mid: 'u2' }),
      row('tool', 'Tool: shell', T(11), { mid: 't9', tool_call_id: 'c1', input: 'pwd' }),
    ]
    expectFrame(rows, drawFromItems(rows, [call({ arguments: 'A' })], false))
  })

  it('an item that opens on a later row of the call (the server split it) keeps the call on /api', () => {
    const rows = turn()
    expectFrame(rows, drawFromItems(rows, [call({ arguments: 'A' }), call({ output: 'B' }, T(3))], false))
  })

  it('a running page keeps the rows from the last turn opener on /api', () => {
    const rows = [...turn(), row('user', 'next', T(10), { mid: 'u2' }), row('assistant', 'stream', T(11), { mid: 'a2' })]
    const out = drawFromItems(rows, [call({ arguments: 'A' }), message('assistant', 'X', T(4)), message('assistant', 'Y', T(11))], true)
    expect(out[2].meta?.input).toBe('A')
    expect(out[5].content).toBe('X')
    expect(out[7]).toBe(rows[7])
    expectFrame(rows, out, [2, 5])
  })

  it('a running page with no turn opener keeps every row', () => {
    const rows = turn().slice(1)
    expectFrame(rows, drawFromItems(rows, [call({ arguments: 'A' }), message('assistant', 'X', T(4))], true))
  })

  it('items of an odd shape change nothing and do not throw', () => {
    const rows = turn()
    const odd = [
      { type: 'message', role: 'assistant', content: 'x', crew: { ts: T(4) } },
      { type: 'message', role: 'assistant', crew: 'x' },
      { type: 'mcp_call', crew: { ts: T(1), tool_call_id: 'c2' }, arguments: 5 },
      { type: 'other' },
    ] as unknown as CrewChatItem[]
    expectFrame(rows, drawFromItems(rows, odd, false))
  })
})
