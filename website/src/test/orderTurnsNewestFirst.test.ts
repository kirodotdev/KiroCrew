/**
 * `orderTurnsNewestFirst`: the row reorder behind the top-down chat layout.
 * Blocks (an opener row plus the rows after it) come out newest first; rows
 * inside a block keep their order, and the row objects are the inputs.
 */
import { describe, it, expect } from 'vitest'
import { groupDisplayItems } from '../pages/chat/groupDisplayItems'
import { endsParkedRow, isParkedRow, opensTurnBlock, orderTurnsNewestFirst } from '../pages/chat/orderTurnsNewestFirst'
import type { ChatMessage } from '../types'
import type { DisplayItem } from '../pages/chat/types'

const msg = (role: string, content = '', extra: Partial<ChatMessage> = {}): ChatMessage =>
  ({ role, content, cls: '', ...extra } as ChatMessage)

const workingTurn = (tag: string) => [msg('assistant', `${tag}-a`), msg('tool', `${tag}-t`), msg('assistant', `${tag}-b`)]

const COMPLETION = [
  '[Subagent completion event]',
  'Agent `53e3e5eb` (kirocrew) completed ✅',
  'Task: map the picker',
  '',
  'done',
].join('\n')

/** First message content of a row, to describe an order compactly. */
const label = (d: DisplayItem): string => {
  if (d.kind === 'single') return d.msg.content
  if (d.kind === 'group') return d.msgs[0].content
  const f = d.items[0]
  return `turn(${f.kind === 'single' ? f.msg.content : f.msgs[0].content})`
}

describe('orderTurnsNewestFirst', () => {
  it('returns no rows and headBlockEnd -1 for an empty list', () => {
    expect(orderTurnsNewestFirst<DisplayItem>([])).toEqual({ rows: [], headBlockEnd: -1, chrono: [] })
  })

  it('leaves a single block in place, with the head block ending at the last row', () => {
    const { turns } = groupDisplayItems([msg('user', 'u1'), ...workingTurn('r1')])
    const out = orderTurnsNewestFirst(turns)
    expect(out.rows).toEqual(turns)
    expect(out.headBlockEnd).toBe(turns.length - 1)
  })

  it('puts the newest turn first and keeps prompt-then-reply inside each turn', () => {
    const { turns } = groupDisplayItems([
      msg('user', 'u1'), msg('assistant', 'a1'),
      msg('user', 'u2'), ...workingTurn('r2'),
      msg('user', 'u3'), msg('assistant', 'a3'),
    ])
    const out = orderTurnsNewestFirst(turns)
    expect(out.rows.map(label)).toEqual(['u3', 'a3', 'u2', 'turn(r2-a)', 'u1', 'a1'])
    expect(out.headBlockEnd).toBe(1)
    // Same objects, not copies: keyed memo and height caches survive.
    for (const r of out.rows) expect(turns).toContain(r)
  })

  it('treats leading non-opener rows as the oldest block', () => {
    const { turns } = groupDisplayItems([
      msg('assistant', 'orphan-reply'), msg('user', 'u1'), msg('assistant', 'a1'),
    ])
    expect(orderTurnsNewestFirst(turns).rows.map(label)).toEqual(['u1', 'a1', 'orphan-reply'])
  })

  it('keeps a compaction card inside the block it landed in', () => {
    const card = msg('assistant', 'compacted', { kind: 'compaction' } as Partial<ChatMessage>)
    const { turns } = groupDisplayItems([
      msg('user', 'u1'), msg('assistant', 'a1'), card,
      msg('user', 'u2'), msg('assistant', 'a2'),
    ])
    expect(orderTurnsNewestFirst(turns).rows.map(label)).toEqual(['u2', 'a2', 'u1', 'a1', 'compacted'])
  })

  it('opens a block on a cron delivery, as the grouper opens a turn on it', () => {
    const cron = msg('inject', 'cron-fired', { meta: { injectKind: 'cron' } } as Partial<ChatMessage>)
    const { turns } = groupDisplayItems([
      msg('user', 'u1'), msg('assistant', 'a1'), cron, msg('assistant', 'cron-reply'),
      msg('user', 'u2'), msg('assistant', 'a2'),
    ])
    // The cron delivery is the prompt of the turn below it (opensDisplayTurn),
    // so its reply sits under it and the block sorts between u2 and u1.
    const out = orderTurnsNewestFirst(turns)
    expect(out.rows.map(label)).toEqual(['u2', 'a2', 'cron-fired', 'cron-reply', 'u1', 'a1'])
    expect(out.headBlockEnd).toBe(1)
  })

  it('keeps a plain inject row inside the block it follows', () => {
    // An inject with no stamped kind dispatches nothing, so it opens no turn.
    const note = msg('inject', 'note')
    const { turns } = groupDisplayItems([
      msg('user', 'u1'), msg('assistant', 'a1'), note, msg('assistant', 'a1b'),
      msg('user', 'u2'), msg('assistant', 'a2'),
    ])
    const out = orderTurnsNewestFirst(turns)
    expect(out.rows.map(label)).toEqual(['u2', 'a2', 'u1', 'turn(a1)'])
    const tail = out.rows[3]
    expect(tail.kind === 'turn' && tail.items.map(i => (i.kind === 'single' ? i.msg.content : ''))).toEqual(['a1', 'note', 'a1b'])
  })

  it('opens a block on a nudge, like a user prompt', () => {
    const { turns } = groupDisplayItems([
      msg('user', 'u1'), msg('assistant', 'a1'), msg('nudge', 'n1'), msg('assistant', 'a2'),
    ])
    const out = orderTurnsNewestFirst(turns)
    expect(out.rows.map(label)).toEqual(['n1', 'a2', 'u1', 'a1'])
    expect(out.headBlockEnd).toBe(1)
  })

  it('starts a newest block for an agent wake turn', () => {
    const endedReply = msg('assistant', 'a1', {
      meta: { turn_stats: { credits: 1 } },
    } as Partial<ChatMessage>)
    const wakeReply = msg('assistant', 'check-in', {
      meta: {
        origin: { kind: 'agent', reason: 'check_in', task_id: 'task-1' },
        turn_stats: { credits: 2 },
      },
    } as Partial<ChatMessage>)
    const { turns } = groupDisplayItems([
      msg('user', 'u1'), endedReply, wakeReply,
    ], { backgroundTasks: true })
    const wake = turns.find(t => t.kind === 'turn' && t.wake)
    expect(wake).toBeDefined()
    expect(opensTurnBlock(wake!)).toBe(true)

    const out = orderTurnsNewestFirst(turns)
    expect(out.rows.map(label)).toEqual(['turn(check-in)', 'u1', 'a1'])
    expect(out.headBlockEnd).toBe(0)
    expect(out.chrono).toEqual([2, 0, 1])
  })

  it('keeps a steer inside the running turn block after its prompt', () => {
    const steered = msg('user', 'steer', { meta: { steer: true } } as Partial<ChatMessage>)
    const { turns } = groupDisplayItems([
      msg('user', 'u1'), msg('assistant', 'a1'), steered, msg('streaming', 'live'),
    ])
    const out = orderTurnsNewestFirst(turns)
    expect(out.rows.map(label)).toEqual(['u1', 'a1', 'steer', 'live'])
    expect(out.headBlockEnd).toBe(turns.length - 1)
    expect(out.chrono).toEqual([0, 1, 2, 3])
  })

  it('keeps an interim fold with its prompt, even though it holds completion openers', () => {
    const synthesis = msg('inject', 'synth', { meta: { injectKind: 'synthesis' } } as Partial<ChatMessage>)
    const { turns } = groupDisplayItems([
      msg('user', 'u0'), msg('assistant', 'a0'),
      msg('user', 'u1'), ...workingTurn('w1'),
      msg('subagent', COMPLETION), ...workingTurn('w2'),
      synthesis, msg('assistant', 'answer'),
    ])
    const interim = turns.find(t => t.kind === 'turn' && t.interim)
    expect(interim).toBeDefined()
    expect(opensTurnBlock(interim!)).toBe(false)
    const out = orderTurnsNewestFirst(turns)
    // u1, its interim fold and the synthesis answer are ONE block, ahead of u0.
    const u1 = out.rows.findIndex(r => label(r) === 'u1')
    const u0 = out.rows.findIndex(r => label(r) === 'u0')
    expect(u1).toBe(0)
    expect(out.rows.indexOf(interim!)).toBeGreaterThan(u1)
    expect(out.rows.indexOf(interim!)).toBeLessThan(u0)
    expect(out.rows.slice(u0).map(label)).toEqual(['u0', 'a0'])
    expect(out.headBlockEnd).toBe(u0 - 1)
  })

  it('accepts a caller-supplied opener test for another row shape', () => {
    const out = orderTurnsNewestFirst(['P1', 'r', 'P2', 'r2', 'r3'], s => s.startsWith('P'))
    expect(out).toEqual({ rows: ['P2', 'r2', 'r3', 'P1', 'r'], headBlockEnd: 2, chrono: [2, 3, 4, 0, 1] })
  })

  it('maps every row back to its chronological index, a leading orphan block included', () => {
    const items = ['orphan', 'P1', 'r1', 'P2']
    const out = orderTurnsNewestFirst(items, s => s.startsWith('P'))
    expect(out.rows).toEqual(['P2', 'P1', 'r1', 'orphan'])
    expect(out.chrono).toEqual([3, 1, 2, 0])
    out.rows.forEach((r, i) => expect(items[out.chrono[i]]).toBe(r))
  })

  describe('a parked prompt whose turn starts', () => {
    const parked = (c: string, id: string) => msg('user', c, { meta: { queuedEntryId: id } } as Partial<ChatMessage>)
    const live = (c: string) => msg('assistant', c, { meta: { turn_end: true } } as Partial<ChatMessage>)
    const stats = (c: string) => msg('assistant', c, { meta: { turn_stats: { credits: 1 } } } as Partial<ChatMessage>)
    const grouped = (rows: ChatMessage[]) => groupDisplayItems(rows, { splitAtTurnEnd: true }).turns
    const flat = (d: DisplayItem): string[] => {
      if (d.kind === 'single') return [d.msg.content]
      if (d.kind === 'group') return d.msgs.map(m => m.content)
      return d.items.flatMap(i => (i.kind === 'single' ? [i.msg.content] : i.msgs.map(m => m.content)))
    }
    const reorder = (items: DisplayItem[]) => orderTurnsNewestFirst(items, opensTurnBlock, isParkedRow, endsParkedRow)
    const order = (rows: ChatMessage[]) => reorder(grouped(rows)).rows.flatMap(flat)

    it('waits above the running turn, in that turn block, while that turn runs', () => {
      const rows = [msg('user', 'A'), msg('tool', 'A-t'), parked('B', 'q1'), msg('assistant', 'A-r')]
      expect(order(rows)).toEqual(['B', 'A', 'A-t', 'A-r'])
      // The live reply streams at the end of the newest block, which is A's.
      const out = reorder(grouped(rows))
      expect(flat(out.rows[out.headBlockEnd]).at(-1)).toBe('A-r')
    })

    it('moves no drawn row relative to another when the running turn ends', () => {
      // React reorders keyed rows by DOM moves, and a moved inline app frame
      // reloads. So each step only inserts rows: the rows drawn before a step
      // keep their relative order after it.
      const all = [
        msg('user', 'A'), msg('tool', 'A-t'), parked('B', 'q1'), parked('C', 'q2'), msg('assistant', 'A-x'), live('A-r'),
        msg('tool', 'B-t'), live('B-r'), msg('tool', 'C-t'), live('C-r'), msg('user', 'D'), msg('assistant', 'D-r'),
      ]
      let before: string[] = []
      for (let n = 1; n <= all.length; n++) {
        const now = order(all.slice(0, n))
        expect(now.filter(c => before.includes(c))).toEqual(before)
        before = now
      }
      expect(before).toEqual(['D', 'D-r', 'C', 'C-t', 'C-r', 'B', 'B-t', 'B-r', 'A', 'A-t', 'A-x', 'A-r'])
    })

    describe('waits for the end of the turn it was sent in, not an earlier end', () => {
      // An end with no prompt waiting marks nothing: the run turn can go on
      // past it, or start with no opener row. Each case has B's turn start only
      // at the end that B waited behind, so no other turn's rows fold into B's.
      const recovery = msg('inject', 'rec', { meta: { injectKind: 'recovery' } } as Partial<ChatMessage>)
      const stop = msg('assistant', 'A-stop', { kind: 'stop_event', meta: { kind: 'stop_event', state: 'stopped', turn_end: true } } as Partial<ChatMessage>)
      const wakeRow = msg('assistant', 'W-r1', { meta: { origin: { kind: 'agent', reason: 'job_end', task_id: 'w1' } } } as Partial<ChatMessage>)
      const completion = msg('subagent', COMPLETION, { meta: { subagentCompletion: {}, label: 'c1' } } as Partial<ChatMessage>)
      const synthesis = msg('inject', 'syn', { meta: { injectKind: 'synthesis' } } as Partial<ChatMessage>)
      const orderWake = (rows: ChatMessage[]) =>
        reorder(groupDisplayItems(rows, { splitAtTurnEnd: true, backgroundTasks: true }).turns).rows.flatMap(flat)

      it('a footer before a Stop card', () => {
        const out = order([msg('user', 'A'), stats('A-r0'), parked('B', 'q1'), msg('tool', 'A-t1'), stop, msg('tool', 'B-t'), live('B-r')])
        expect(out).toEqual(['B', 'B-t', 'B-r', 'A', 'A-r0', 'A-t1', 'A-stop'])
      })

      it('a footer before an error card and a recovery', () => {
        const out = order([
          msg('user', 'A'), msg('tool', 'A-t'), stats('A-r'), msg('error', 'lost'), recovery, msg('assistant', 'A-r2'),
          parked('B', 'q1'), live('A-r3'), msg('tool', 'B-t'), live('B-r'),
        ])
        expect(out).toEqual(['B', 'B-t', 'B-r', 'A', 'A-t', 'A-r', 'lost', 'rec', 'A-r2', 'A-r3'])
      })

      it('a synthesis turn', () => {
        const out = order([
          msg('user', 'A'), live('A-r'), completion, live('c1-r'), synthesis, parked('B', 'q1'), live('syn-r'),
          msg('tool', 'B-t'), live('B-r'),
        ])
        expect(out.slice(0, 3)).toEqual(['B', 'B-t', 'B-r'])
        expect(out.indexOf('syn-r')).toBeGreaterThan(out.indexOf('syn'))
      })

      it('a wake turn', () => {
        const out = orderWake([
          msg('user', 'A'), live('A-r'), wakeRow, parked('B', 'q1'), msg('tool', 'W-t'), live('W-r2'),
          msg('tool', 'B-t'), live('B-r'),
        ])
        expect(out).toEqual(['B', 'B-t', 'B-r', 'W-r1', 'W-t', 'W-r2', 'A', 'A-r'])
      })
    })

    it('heads the newest block once the running turn ends (live turn_end mark)', () => {
      const out = order([
        msg('user', 'A'), parked('B', 'q1'), msg('tool', 'A-t'), live('A-r'),
        msg('tool', 'B-t'), msg('assistant', 'B-r'),
      ])
      expect(out).toEqual(['B', 'B-t', 'B-r', 'A', 'A-t', 'A-r'])
    })

    it('does not end the turn at a footer with no mark', () => {
      // A footer is also written on a turn that a recovery then takes up again.
      // A transcript written before the gateway marked turn ends keeps B's turn
      // in the block B waited in.
      const out = order([
        msg('user', 'A'), parked('B', 'q1'), msg('tool', 'A-t'), stats('A-r'),
        msg('tool', 'B-t'), msg('assistant', 'B-r'),
      ])
      expect(out).toEqual(['B', 'A', 'A-t', 'A-r', 'B-t', 'B-r'])
    })

    it('ends the turn above a parked prompt that carries the mark', () => {
      // The gateway marks the newest row. When the turn wrote nothing after B,
      // that row is B's own.
      const marked = (c: string, id: string) => msg('user', c, { meta: { queuedEntryId: id, turn_end: true } } as Partial<ChatMessage>)
      const one = order([msg('user', 'A'), msg('tool', 'A-t'), marked('B', 'q1'), msg('tool', 'B-t'), live('B-r')])
      expect(one).toEqual(['B', 'B-t', 'B-r', 'A', 'A-t'])
      // With B waiting first, B's turn starts at the mark on C, and C waits.
      const two = order([
        msg('user', 'A'), msg('tool', 'A-t'), parked('B', 'q1'), marked('C', 'q2'),
        msg('tool', 'B-t'), live('B-r'), msg('tool', 'C-t'), live('C-r'),
      ])
      expect(two).toEqual(['C', 'C-t', 'C-r', 'B', 'B-t', 'B-r', 'A', 'A-t'])
    })

    it('does not end the turn at a reply a recovery inject resumes', () => {
      const recovery = msg('inject', 'rec', { meta: { injectKind: 'recovery' } } as Partial<ChatMessage>)
      const out = order([msg('user', 'A'), parked('B', 'q1'), msg('tool', 'A-t'), stats('A-r'), recovery, msg('assistant', 'A-r2')])
      expect(out).toEqual(['B', 'A', 'A-t', 'A-r', 'rec', 'A-r2'])
    })

    describe('ends a cut or stopped turn only at the gateway mark', () => {
      // A lost connection: the runner puts the footer on the last reply, writes
      // an error card, then a `recovery` inject resumes the same turn. The
      // gateway marks no row before that recovery (`_mark_turn_end`).
      const recovery = msg('inject', 'rec', { meta: { injectKind: 'recovery' } } as Partial<ChatMessage>)
      const notice = msg('assistant', 'compacted', { meta: { kind: 'compaction' } } as Partial<ChatMessage>)
      const envelope = msg('assistant', 'wf', { meta: { kind: 'workflow_result' } } as Partial<ChatMessage>)

      it('keeps the turn open past an error card', () => {
        const out = order([
          msg('user', 'A'), parked('B', 'q1'), msg('tool', 'A-t'), stats('A-r'), msg('error', 'lost'), recovery,
          msg('assistant', 'A-r2'), live('A-r3'), msg('tool', 'B-t'), live('B-r'),
        ])
        expect(out).toEqual(['B', 'B-t', 'B-r', 'A', 'A-t', 'A-r', 'lost', 'rec', 'A-r2', 'A-r3'])
      })

      it('keeps the turn open past a system notice and an envelope', () => {
        const out = order([
          msg('user', 'A'), parked('B', 'q1'), stats('A-r'), notice, envelope, recovery, live('A-r2'),
          msg('tool', 'B-t'), live('B-r'),
        ])
        expect(out).toEqual(['B', 'B-t', 'B-r', 'A', 'A-r', 'compacted', 'wf', 'rec', 'A-r2'])
      })

      it('ends the turn at an error card the gateway marked as its last', () => {
        const out = order([
          msg('user', 'A'), parked('B', 'q1'), stats('A-r'), msg('error', 'lost', { meta: { turn_end: true } } as Partial<ChatMessage>),
          msg('tool', 'B-t'), live('B-r'),
        ])
        expect(out).toEqual(['B', 'B-t', 'B-r', 'A', 'A-r', 'lost'])
      })

      it('keeps the turn open past a tool row after the footer', () => {
        const out = order([
          msg('user', 'A'), parked('B', 'q1'), stats('A-r1'), msg('tool', 'A-t2'), msg('error', 'lost'), recovery,
          live('A-r2'), msg('tool', 'B-t'), live('B-r'),
        ])
        expect(out).toEqual(['B', 'B-t', 'B-r', 'A', 'A-r1', 'A-t2', 'lost', 'rec', 'A-r2'])
      })

      it('keeps the partial reply a Stop writes after its card', () => {
        const card = msg('assistant', 'A-stop', { kind: 'stop_event', meta: { kind: 'stop_event', state: 'stopped' } } as Partial<ChatMessage>)
        const partial = msg('assistant', 'A-p', { meta: { turn_stats: { credits: 1 }, turn_end: true } } as Partial<ChatMessage>)
        const out = order([msg('user', 'A'), parked('B', 'q1'), card, partial, msg('tool', 'B-t'), live('B-r')])
        expect(out).toEqual(['B', 'B-t', 'B-r', 'A', 'A-stop', 'A-p'])
      })

      it('ends the turn at the cut reply when the gateway marks it', () => {
        const cut = msg('assistant', 'A-r', { meta: { turn_stats: { credits: 1 }, turn_end: true } } as Partial<ChatMessage>)
        const out = order([msg('user', 'A'), parked('B', 'q1'), cut, msg('tool', 'B-t'), live('B-r')])
        expect(out).toEqual(['B', 'B-t', 'B-r', 'A', 'A-r'])
      })
    })

    it('drains two parked prompts one after the other', () => {
      const out = order([
        msg('user', 'A'), parked('B', 'q1'), parked('C', 'q2'), live('A-r'),
        msg('tool', 'B-t'), live('B-r'),
        msg('tool', 'C-t'), msg('assistant', 'C-r'),
      ])
      expect(out).toEqual(['C', 'C-t', 'C-r', 'B', 'B-t', 'B-r', 'A', 'A-r'])
    })

    it('keeps every chronological index and the head block end', () => {
      const rows = [msg('user', 'A'), parked('B', 'q1'), live('A-r'), msg('tool', 'B-t'), msg('assistant', 'B-r')]
      const items = grouped(rows)
      const out = reorder(items)
      out.rows.forEach((r, i) => expect(items[out.chrono[i]]).toBe(r))
      expect([...out.chrono].sort((a, b) => a - b)).toEqual(items.map((_, i) => i))
      // Rows: B, then B's tool and reply, then A's block; the head block ends before A.
      expect(flat(out.rows[out.headBlockEnd]).at(-1)).toBe('B-r')
      expect(flat(out.rows[out.headBlockEnd + 1])[0]).toBe('A')
    })

    it('moves nothing with the default predicates, which the SDK message list uses', () => {
      const rows = [msg('user', 'A'), parked('B', 'q1'), msg('tool', 'A-t'), live('A-r'), msg('tool', 'B-t'), msg('assistant', 'B-r')]
      const items = groupDisplayItems(rows).turns
      const out = orderTurnsNewestFirst(items)
      expect(out.rows).toEqual(items)
      expect(out.chrono).toEqual(items.map((_, i) => i))
    })

    it('leaves the grouping alone with the option off', () => {
      const rows = [msg('user', 'A'), parked('B', 'q1'), msg('tool', 'A-t'), live('A-r'), msg('tool', 'B-t'), msg('assistant', 'B-r')]
      expect(groupDisplayItems(rows, { splitAtTurnEnd: false })).toEqual(groupDisplayItems(rows))
      // On the same rows with no parked prompt the option changes nothing either.
      const plain = [msg('user', 'A'), msg('tool', 'A-t'), live('A-r'), msg('user', 'C'), msg('assistant', 'C-r')]
      expect(groupDisplayItems(plain, { splitAtTurnEnd: true })).toEqual(groupDisplayItems(plain))
    })
  })
})
