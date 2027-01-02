import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'
import type { ChatMessage } from '../../types'
import { isStatusRow } from '../../app-sdk/protocol'
import {
  crewmateBubbleClass,
  crewmateRunPosition,
  filterCrewmateChat,
  isCrewmateChatRow,
  isCrewmateSpeech,
  opensCrewmateRun,
  crewmateRowClass,
  withQueuedAsBubbles,
  awaitingCrewmateReply,
} from './crewmateBubbles'
import { CREWMATE_BROWSER_ROLE, filterCrewmateChatWithLiveCards } from './crewmateLiveCards'

const at = (iso: string) => iso
const user = (ts: string, content = 'hi'): ChatMessage => ({ role: 'user', content, cls: 'msg msg-u', ts })
const said = (ts: string, content = 'Found the cause.'): ChatMessage => ({ role: 'assistant', content, cls: '', ts })
const tool = (ts: string): ChatMessage => ({ role: 'tool', content: '🔧 gh issue list', cls: '', ts, meta: { tool_call_id: `tc-${ts}` } })
/** A `spawn_run` launch row as the gateway persists it: a tool row whose
 *  output carries the launch header and one line per accepted worker. */
const spawn = (ts: string): ChatMessage => ({
  role: 'tool', content: '🔧 spawn_run', cls: '', ts,
  meta: { tool_call_id: `spawn-${ts}`, tool_name: 'spawn_run', output: 'Spawned 1 subagent(s).\n  3f9c1e2a (default): Bisect on main\n' },
})

describe('filterCrewmateChat', () => {
  it('drops the machinery and keeps what the mate says plus the user', () => {
    const rows: ChatMessage[] = [
      user(at('2026-09-20T09:12:00Z')),
      tool(at('2026-09-20T09:12:06Z')),
      { role: 'thinking', content: 'reasoning', cls: '', ts: at('2026-09-20T09:12:07Z') },
      said(at('2026-09-20T09:14:10Z')),
      { role: 'nudge', content: '[auto-nudge cycle 41]\nPatrol.', cls: 'msg msg-nudge', ts: at('2026-09-20T10:00:00Z'), meta: { nudge: { cycle: 41 } } },
      tool(at('2026-09-20T10:00:04Z')),
      // The say-nothing row a quiet patrol ends on.
      said(at('2026-09-20T10:00:09Z'), '\u200B'),
      { role: 'inject', content: '[Cron notification from "nightly"]\nSweep.\n[End of cron notification]', cls: 'msg msg-sys', ts: at('2026-09-21T02:00:00Z'), meta: { injectKind: 'cron', cronLabel: 'nightly' } },
      { role: 'subagent', content: '[Subagent completion event]\nAgent `7c2e91ab` completed ✅', cls: 'msg msg-sys', ts: at('2026-09-22T06:50:12Z') },
      said(at('2026-09-22T06:51:04Z'), 'Root cause of #4213: …'),
      { role: 'tool_call', content: 'x', cls: '', ts: at('2026-09-22T06:51:05Z') },
      { role: 'tool_result', content: 'y', cls: '', ts: at('2026-09-22T06:51:06Z') },
      // Turn-end marker and a state-only system row: nothing draws them.
      { role: 'done', content: '', cls: '', ts: at('2026-09-22T06:51:07Z') },
      { role: 'system', content: 'session reset', cls: '', ts: at('2026-09-22T06:51:08Z') },
    ]
    expect(filterCrewmateChat(rows).map(m => [m.role, m.ts])).toEqual([
      ['user', '2026-09-20T09:12:00Z'],
      ['assistant', '2026-09-20T09:14:10Z'],
      ['assistant', '2026-09-22T06:51:04Z'],
    ])
  })

  it('keeps rows that need or inform the user: errors, files, approvals, the live stream', () => {
    const rows: ChatMessage[] = [
      { role: 'error', content: 'boom', cls: '', ts: at('2026-09-22T06:00:00Z') },
      { role: 'file', content: '{"path":"/a.txt"}', cls: '', ts: at('2026-09-22T06:00:02Z') },
      { role: 'permission', content: 'approve?', cls: '', ts: at('2026-09-22T06:00:03Z'), meta: { approval_id: 'a1' } },
      { role: 'mcp_oauth', content: 'auth', cls: '', ts: at('2026-09-22T06:00:04Z') },
      { role: 'streaming', content: 'typing…', cls: '' },
    ]
    expect(filterCrewmateChat(rows)).toBe(rows)
    for (const m of rows) expect(isCrewmateChatRow(m)).toBe(true)
  })

  it('hides runtime notices regardless of kind without mutating the audit history', () => {
    const notices: ChatMessage[] = ['empty_turn', 'arm_refusal', 'model_fallback', undefined].map(kind => ({
      role: 'notice', content: 'runtime detail', cls: '', meta: kind ? { kind } : undefined,
    }))
    expect(filterCrewmateChat(notices)).toEqual([])
    expect(notices).toHaveLength(4)
  })

  it('hides the pending links of the transient-retry ladder; the give-up and any other error stay', () => {
    // The ladder writes its progress under the `error` role with a wire token
    // in `meta.notice`. A pending link ("retrying…" / "resuming…", which the
    // main chat settles to "Connection restored") is the runtime talking about
    // itself: the turn is already re-queued and the person can do nothing
    // with it, so it is dropped like a `notice` row. The terminal give-up is
    // the one shape the person must act on and keeps drawing, as does every
    // error row that is not the ladder's. Fails if the filter drops errors by
    // role, or if it keeps the pending links and a patroller stacks one
    // "Connection restored" card per retried wake again.
    const retrying: ChatMessage = { role: 'error', content: '⟳ Backend hiccup — retrying…', cls: '', ts: at('2026-10-20T11:00:00Z'), meta: { notice: 'transient_retrying' } }
    const resuming: ChatMessage = { role: 'error', content: '⟳ Backend hiccup — resuming…', cls: '', ts: at('2026-10-20T11:00:01Z'), meta: { notice: 'transient_resuming' } }
    // Persisted by a gateway that predates the token: classified by content, as
    // `gatewayNotice.ts` does.
    const legacyRetrying: ChatMessage = { role: 'error', content: '⟳ Backend hiccup — retrying…', cls: '', ts: at('2026-10-20T11:00:02Z') }
    const giveUp: ChatMessage = { role: 'error', content: '⟳ Backend hiccup — please retry.', cls: '', ts: at('2026-10-20T11:00:03Z'), meta: { notice: 'transient_give_up' } }
    const other: ChatMessage = { role: 'error', content: '❌ Something else entirely', cls: '', ts: at('2026-10-20T11:00:04Z') }
    expect(isCrewmateChatRow(retrying)).toBe(false)
    expect(isCrewmateChatRow(resuming)).toBe(false)
    expect(isCrewmateChatRow(legacyRetrying)).toBe(false)
    expect(isCrewmateChatRow(giveUp)).toBe(true)
    expect(isCrewmateChatRow(other)).toBe(true)
    expect(filterCrewmateChat([retrying, said(at('2026-10-20T11:00:05Z')), resuming, legacyRetrying, giveUp, other]))
      .toEqual([said(at('2026-10-20T11:00:05Z')), giveUp, other])
  })

  it('an all-machinery transcript filters to nothing (so the empty hint can show)', () => {
    const rows: ChatMessage[] = [
      { role: 'nudge', content: '[auto-nudge cycle 1]', cls: '', ts: at('2026-09-22T04:00:00Z') },
      tool(at('2026-09-22T04:00:04Z')),
      said(at('2026-09-22T04:00:09Z'), '\u200B'),
      { role: 'done', content: '', cls: '', ts: at('2026-09-22T04:00:10Z') },
      // A resolved approval draws nothing (its renderer returns null); kept, it
      // would count as content and hide the quiet hint behind a blank chat.
      { role: 'permission', content: 'ok?', cls: '', ts: at('2026-09-22T04:00:11Z'), meta: { approval_id: 'a1', resolved: 'approved' } },
    ]
    expect(filterCrewmateChat(rows)).toEqual([])
  })

  it('a pending approval is kept, a resolved one is not — whatever the resolution', () => {
    expect(isCrewmateChatRow({ role: 'permission', content: 'ok?', cls: '', meta: { approval_id: 'a1' } })).toBe(true)
    for (const resolved of ['approved', 'denied', 'cancelled', true]) {
      expect(isCrewmateChatRow({ role: 'permission', content: 'ok?', cls: '', meta: { approval_id: 'a1', resolved } })).toBe(false)
    }
  })

  it('the stop card is the one system row that is drawn', () => {
    const stop: ChatMessage = { role: 'system', content: '{"kind":"stop_event"}', cls: '', ts: at('2026-09-22T06:00:00Z'), kind: 'stop_event', meta: { kind: 'stop_event' } }
    expect(isCrewmateChatRow(stop)).toBe(true)
  })

  it('hides gateway status written under the assistant role', () => {
    const compaction: ChatMessage = { role: 'assistant', content: 'Context summary…', cls: '', ts: at('2026-09-22T06:00:00Z'), meta: { kind: 'compaction' } }
    expect(isCrewmateChatRow(compaction)).toBe(false)
  })

  it('returns the same array when nothing is dropped', () => {
    const rows = [user(at('2026-09-20T09:12:00Z')), said(at('2026-09-20T09:14:10Z'))]
    expect(filterCrewmateChat(rows)).toBe(rows)
  })
})

describe('filterCrewmateChat and a spawn_run launch', () => {
  // A crewmate's chat hands work to worker sessions and starts no sub-agents
  // (the 2026-10-17 crewmate-chat decision entry, shipped in PR #22444),
  // so a launch row, from scrollback written before that, is machinery like any tool row.
  it('draws no spawn_run launch row', () => {
    const opener = user(at('2026-10-16T06:40:00Z'), 'Take it first.')
    const onIt = said(at('2026-10-16T06:40:19Z'), 'On it.')
    const launch = spawn(at('2026-10-16T06:40:26Z'))
    expect(isCrewmateChatRow(launch)).toBe(false)
    expect(filterCrewmateChat([opener, onIt, launch])).toEqual([opener, onIt])
  })
})

describe('filterCrewmateChat during a running turn', () => {
  const thinking = (ts: string): ChatMessage => ({ role: 'thinking', content: 'reasoning', cls: '', ts })
  const done = (ts: string, of: ChatMessage): ChatMessage => ({ role: 'tool', content: '✅ gh issue list', cls: '', ts, meta: { tool_call_id: of.meta!.tool_call_id } })
  const opener = user(at('2026-09-20T09:12:00Z'))
  const liveThinking = thinking(at('2026-09-20T09:12:02Z'))
  const liveTool = tool(at('2026-09-20T09:12:06Z'))
  const liveDone = done(at('2026-09-20T09:12:07Z'), liveTool)

  it('the transcript never draws progress rows — the live step is the status line, not a row (#18238)', () => {
    const drawn = filterCrewmateChat([opener, liveThinking, liveTool, liveDone])
    expect(drawn).toEqual([opener])
  })

  it("a live tool row between two replies does not reshape the run (no mid-turn footer)", () => {
    const a = said(at('2026-09-20T09:12:01Z'), 'Looking now.')
    const b = said(at('2026-09-20T09:12:30Z'), 'Found it.')
    const transcript = [opener, a, liveTool, b]
    const drawn = filterCrewmateChat(transcript)
    expect(crewmateRunPosition(drawn, drawn.indexOf(a), transcript)).toBe('start')
    expect(crewmateRunPosition(drawn, drawn.indexOf(b), transcript)).toBe('end')
  })
})

describe('crewmateRunPosition', () => {
  const t0 = Date.parse('2026-09-22T06:51:04Z')
  const iso = (offsetMs: number) => new Date(t0 + offsetMs).toISOString()

  it('stamps a three-message run first / middle / last', () => {
    const rows = [user(iso(-60_000)), said(iso(0)), said(iso(27_000)), said(iso(66_000))]
    expect(rows.map((_, i) => rows[i].role === 'assistant' ? crewmateRunPosition(rows, i) : null))
      .toEqual([null, 'start', 'cont', 'end'])
  })

  it('a lone message is single', () => {
    const rows = [user(iso(-60_000)), said(iso(0)), user(iso(30_000))]
    expect(crewmateRunPosition(rows, 1)).toBe('single')
  })

  it('the count of what an ended credential dropped is drawn, the notice of the pause is not', () => {
    const row = (role: string, meta: object): ChatMessage => ({ role, content: 'x', cls: '', ts: iso(0), meta: { kind: 'crew_paused_notice', bot: true, ...meta } })
    expect(isCrewmateChatRow(row('card', { dropped: 2 }))).toBe(true)
    expect(isCrewmateChatRow(row('notice', { credential_ended: true }))).toBe(false)
  })

  it("a change card joins the reply that explains it, so it sits under the mate's avatar", () => {
    const card: ChatMessage = { role: 'card', content: 'Shorter replies', cls: 'msg msg-card', ts: iso(5_000) }
    // Drawn: user, card, reply. The tool step that proposed the card is filtered.
    const transcript = [user(iso(-60_000)), tool(iso(1_000)), card, said(iso(9_000))]
    const rows = filterCrewmateChat(transcript)
    expect(rows.map(r => r.role)).toEqual(['user', 'card', 'assistant'])
    // The card opens the run (it carries the author line); the reply continues it.
    expect(crewmateRunPosition(rows, 1, transcript)).toBe('start')
    expect(crewmateRunPosition(rows, 2, transcript)).toBe('end')
    // A short acknowledgement before the proposal keeps the author line on top.
    const withAck = [user(iso(-60_000)), said(iso(0), 'Checking.'), tool(iso(1_000)), card, said(iso(9_000))]
    const drawn = filterCrewmateChat(withAck)
    expect(drawn.map((_, i) => crewmateRunPosition(drawn, i, withAck)).slice(1)).toEqual(['start', 'cont', 'end'])
  })

  it('a user message breaks the run', () => {
    const rows = [said(iso(0)), user(iso(10_000)), said(iso(20_000))]
    expect(crewmateRunPosition(rows, 0)).toBe('single')
    expect(crewmateRunPosition(rows, 2)).toBe('single')
  })

  it('a run is one turn: a filtered patrol wake between two replies starts a new run', () => {
    // Two turns three minutes apart: turn 1 (one reply), a nudge the filter
    // drops, turn 2 (two replies). Drawn adjacency alone would chain all three.
    const transcript: ChatMessage[] = [
      said(iso(0)),
      { role: 'nudge', content: '[auto-nudge cycle 2]', cls: '', ts: iso(120_000) },
      tool(iso(150_000)),
      said(iso(180_000)),
      said(iso(190_000)),
    ]
    const drawn = filterCrewmateChat(transcript)
    expect(drawn.map((m) => m.content)).toEqual([transcript[0].content, transcript[3].content, transcript[4].content])
    expect(crewmateRunPosition(drawn, 0, transcript)).toBe('single')
    expect(crewmateRunPosition(drawn, 1, transcript)).toBe('start')
    expect(crewmateRunPosition(drawn, 2, transcript)).toBe('end')
  })

  it("a turn's own machinery between two replies does not split the run", () => {
    const transcript: ChatMessage[] = [
      said(iso(0)),
      tool(iso(5_000)),
      { role: 'thinking', content: '…', cls: '', ts: iso(6_000) },
      { role: 'done', content: '', cls: '', ts: iso(7_000) },
      said(iso(8_000)),
    ]
    const drawn = filterCrewmateChat(transcript)
    expect(crewmateRunPosition(drawn, 0, transcript)).toBe('start')
    expect(crewmateRunPosition(drawn, 1, transcript)).toBe('end')
  })

  it('an envelope between two replies is a turn boundary too', () => {
    for (const role of ['inject', 'subagent']) {
      const transcript: ChatMessage[] = [
        said(iso(0)),
        { role, content: '[Cron notification …]', cls: '', ts: iso(60_000) },
        said(iso(120_000)),
      ]
      const drawn = filterCrewmateChat(transcript)
      expect(crewmateRunPosition(drawn, 0, transcript)).toBe('single')
      expect(crewmateRunPosition(drawn, 1, transcript)).toBe('single')
    }
  })

  it('a completion envelope written under the ASSISTANT role is a turn boundary too', () => {
    // The gateway lands a workflow or sub-agent result as an assistant row and
    // that result wakes a follow-up turn. Filtered out of the drawn list, it must
    // still split the two replies it sits between — an assistant row is not
    // pass-through when it is an envelope.
    const envelopes: ChatMessage[] = [
      { role: 'assistant', content: '[Workflow completion event]\nWorkflow `triage` (wf_9f2c) → **finished**\n\nDone.', cls: '', ts: iso(60_000) },
      { role: 'assistant', content: '[Subagent completion event]\nAgent `w-triage-2` ✅\n\nTriaged 4 issues.', cls: '', ts: iso(60_000) },
      { role: 'assistant', content: '[Subagent batch completion event]\nBatch results 1/2 — 3 of 6 delivered, 3 still running.\n\n- w1 ✅', cls: '', ts: iso(60_000) },
    ]
    for (const envelope of envelopes) {
      const transcript: ChatMessage[] = [said(iso(0)), envelope, said(iso(120_000))]
      const drawn = filterCrewmateChat(transcript)
      expect(drawn).toHaveLength(2)
      expect(crewmateRunPosition(drawn, 0, transcript)).toBe('single')
      expect(crewmateRunPosition(drawn, 1, transcript)).toBe('single')
    }
    // …while an assistant row that only QUOTES the prefix is speech, drawn, and
    // breaks the run as any drawn row does (the neighbour is the quote itself).
    const quoted: ChatMessage = { role: 'assistant', content: '[Subagent completion event] is the header my sub-agents send back.', cls: '', ts: iso(60_000) }
    const transcript: ChatMessage[] = [said(iso(0)), quoted, said(iso(120_000))]
    const drawn = filterCrewmateChat(transcript)
    expect(drawn).toHaveLength(3)
    expect(crewmateRunPosition(drawn, 0, transcript)).toBe('start')
    expect(crewmateRunPosition(drawn, 1, transcript)).toBe('cont')
    expect(crewmateRunPosition(drawn, 2, transcript)).toBe('end')
  })

  it('a long silence inside one turn does not break the run (no time rule)', () => {
    const rows = [said(iso(0)), said(iso(30 * 60_000))]
    expect(crewmateRunPosition(rows, 0, rows)).toBe('start')
    expect(crewmateRunPosition(rows, 1, rows)).toBe('end')
  })

  it('a streaming row with no timestamp continues the run', () => {
    const rows: ChatMessage[] = [said(iso(0)), { role: 'streaming', content: 'more…', cls: '' }]
    expect(crewmateRunPosition(rows, 0)).toBe('start')
    expect(crewmateRunPosition(rows, 1)).toBe('end')
  })

  it('a resolved approval between two messages does not split the run', () => {
    const rows: ChatMessage[] = [
      said(iso(0)),
      { role: 'permission', content: 'ok?', cls: '', ts: iso(5_000), meta: { approval_id: 'a1', resolved: 'approved' } },
      said(iso(20_000)),
    ]
    expect(crewmateRunPosition(rows, 0)).toBe('start')
    expect(crewmateRunPosition(rows, 2)).toBe('end')
  })

  it('a stop card is drawn, so it breaks the run like any row the user sees', () => {
    const rows: ChatMessage[] = [
      said(iso(0)),
      { role: 'system', content: '{"kind":"stop_event"}', cls: '', ts: iso(5_000), kind: 'stop_event', meta: { kind: 'stop_event', state: 'stopped' } },
      said(iso(20_000)),
    ]
    expect(crewmateRunPosition(rows, 0)).toBe('single')
    expect(crewmateRunPosition(rows, 2)).toBe('single')
  })

  it('a pending approval is a boundary the user sees, so it breaks the run', () => {
    const rows: ChatMessage[] = [
      said(iso(0)),
      { role: 'permission', content: 'ok?', cls: '', ts: iso(5_000), meta: { approval_id: 'a1' } },
      said(iso(20_000)),
    ]
    expect(crewmateRunPosition(rows, 0)).toBe('single')
    expect(crewmateRunPosition(rows, 2)).toBe('single')
  })

  it('only the run opener carries the author line', () => {
    expect(opensCrewmateRun('single')).toBe(true)
    expect(opensCrewmateRun('start')).toBe(true)
    expect(opensCrewmateRun('cont')).toBe(false)
    expect(opensCrewmateRun('end')).toBe(false)
  })
})

describe('crewmateBubbleClass', () => {
  it('applies the corner rule on the left side only', () => {
    expect(crewmateBubbleClass('single')).toMatch(/\brounded-2xl\b/)
    expect(crewmateBubbleClass('single')).not.toMatch(/rounded-(bl|tl|l)-md/)
    expect(crewmateBubbleClass('start')).toMatch(/\brounded-bl-md\b/)
    expect(crewmateBubbleClass('start')).not.toMatch(/rounded-tl-md|rounded-l-md/)
    expect(crewmateBubbleClass('cont')).toMatch(/\brounded-l-md\b/)
    expect(crewmateBubbleClass('end')).toMatch(/\brounded-tl-md\b/)
    expect(crewmateBubbleClass('end')).not.toMatch(/rounded-bl-md|rounded-l-md/)
    for (const pos of ['single', 'start', 'cont', 'end'] as const) {
      expect(crewmateBubbleClass(pos)).not.toMatch(/rounded-(r|tr|br)-/)
      // Filled neutral gray, no border (#17839): the user's bubble opposite is
      // the accent-filled one, so the two speakers never share a surface. The
      // fill and its token scope are the `.crewmate-bubble` rule in index.css
      // (the gray is `--bg-hover`, with nested surfaces moved one step off it),
      // not a bare utility that would paint the fill in its contents' colour.
      expect(crewmateBubbleClass(pos)).toMatch(/\bcrewmate-bubble\b/)
      expect(crewmateBubbleClass(pos)).not.toMatch(/\bbg-(card|transparent|elevated|accent|bg-hover)\b/)
      expect(crewmateBubbleClass(pos)).not.toMatch(/(^|\s)border(\s|$)/)
      // Forced-colors mode drops fills, so a border is drawn there and only there.
      expect(crewmateBubbleClass(pos)).toMatch(/\bforced-colors:border\b/)
    }
  })

  // The bubble fits its text like the user's bubble (`w-fit max-w-full`), and
  // the content column the transcript row clamps to --mc-content-width
  // (Settings → Chat → Content Width) is its only cap: a fixed measure
  // (`max-w-[72ch]`) would stop every reply short of the column whatever the
  // setting says. A widget frame, a mermaid diagram or a `[GRILL:]` card has no
  // width of its own to fit to (`data-fills-bubble`), so a bubble that holds
  // one spans the column instead of collapsing around it. The pixel widths are measured in a real browser
  // by scripts/capture-crewmate-bubble-width.mjs.
  it('fits its text up to the content column, and spans the column around a widget or diagram', () => {
    for (const pos of ['single', 'start', 'cont', 'end'] as const) {
      const cls = crewmateBubbleClass(pos)
      expect(cls).toMatch(/(^|\s)w-fit(\s|$)/)
      expect(cls).toMatch(/(^|\s)max-w-full(\s|$)/)
      expect(cls).not.toMatch(/(^|\s)max-w-(?!full(\s|$))/)
      expect(cls).toMatch(/(^|\s)has-\[\[data-fills-bubble\]\]:w-full(\s|$)/)
      expect(cls).not.toMatch(/(^|\s)w-(?!fit(\s|$))[^\s]*/)
    }
  })
})

/** The frontend half of the shared pin: the backend's `is_speech_row`
 *  (`src/kiro_crew/dashboard/system_notices.py`, tested by
 *  `test/test_members_preview_speech_only.py`) reads the SAME file, so what the
 *  chat draws and what the roster quotes cannot drift apart silently. The chat
 *  draws the crewmate's rows through
 *  `isCrewmateSpeech` (and the user's through `isCrewmateChatRow`, which drops the
 *  legacy user-role sub-agent envelope), so that is the composition pinned here —
 *  the functions the chat really calls, not a second exported spelling. */
const isSpeechRow = (m: ChatMessage): boolean => (m.role === 'user' ? isCrewmateChatRow(m) : isCrewmateSpeech(m))

describe('speech twins agree (shared fixture)', () => {
  const FIXTURE = path.resolve(__dirname, '../../../../test/fixtures/crewmate_speech_rows.json')
  type Case = { name: string; role: string; content: string; meta?: Record<string, unknown>; kind?: string; speech: boolean; status?: boolean; frontend_only?: boolean }
  const cases: Case[] = JSON.parse(readFileSync(FIXTURE, 'utf8')).cases
  it('has enough rows to mean something', () => { expect(cases.length).toBeGreaterThanOrEqual(10) })
  for (const c of cases) {
    it(c.name, () => {
      const row: ChatMessage = { role: c.role, content: c.content, cls: '', ts: '2026-09-22T06:00:00Z', meta: c.meta, kind: c.kind }
      expect(isSpeechRow(row)).toBe(c.speech)
    })
  }
  it('has status rows under every role the gateway writes them with', () => {
    expect(new Set(cases.filter(c => c.status).map(c => c.role))).toEqual(new Set(['assistant', 'subagent', 'user']))
  })
  for (const c of cases) {
    it(`isStatusRow: ${c.name}`, () => {
      const row: ChatMessage = { role: c.role, content: c.content, cls: '', ts: '2026-09-22T06:00:00Z', meta: c.meta, kind: c.kind }
      expect(isStatusRow(row)).toBe(c.status === true)
      if (c.status) expect(c.speech).toBe(false)
    })
  }
})

describe('crewmateRowClass', () => {
  it('keeps air between adjacent bubbles of a run, and more above a run opener', () => {
    // Two bordered bubbles 2px apart read as one surface with a seam (#16974
    // review); inside a run they sit 6px apart, and a run opens with 12px --
    // the only thing separating two turns now that no author line does.
    expect(crewmateRowClass('cont')).toBe('mt-1.5')
    expect(crewmateRowClass('end')).toBe('mt-1.5')
    expect(crewmateRowClass('start')).toBe('mt-3')
    expect(crewmateRowClass('single')).toBe('mt-3')
  })
})


describe('withQueuedAsBubbles', () => {
  const queuedRow = (id: string, content: string, sendId?: string): ChatMessage =>
    ({ role: 'queued', content, cls: 'msg msg-queued', ts: '2026-10-14T08:00:02Z', meta: { queueId: id, ...(sendId ? { sendId } : {}) } })

  it('draws a queued message where it was sent, so a later reply sits below it', () => {
    const q = queuedRow('q1', 'second')
    const out = withQueuedAsBubbles([user('2026-10-14T08:00:00Z', 'first'), q, said('2026-10-14T08:00:03Z', 'reply to first')], [q])
    expect(out.map(m => [m.role, m.content])).toEqual([['user', 'first'], ['user', 'second'], ['assistant', 'reply to first']])
    expect(out[1].meta?.queuedBubble).toBe(true)
  })

  it('drops queued rows the chat does not draw and the requeued twin of a shown send', () => {
    const shown: ChatMessage = { ...user('2026-10-14T08:00:00Z', 'asked'), meta: { sendId: 's1' } }
    const twin = queuedRow('q1', 'asked', 's1')
    const hidden = queuedRow('q2', 'system delivery')
    expect(withQueuedAsBubbles([shown, twin, hidden], [twin]).map(m => m.content)).toEqual(['asked'])
  })

  it('draws no bubble for an injected entry: a cron notification or an app message', () => {
    const cron: ChatMessage = { role: 'queued', content: '[Cron notification from "nightly"]\nSweep.\n[End of cron notification]', cls: 'msg msg-queued', meta: { cronLabel: 'nightly', queue_id: 'q1' } }
    const hydrated: ChatMessage = { role: 'queued', content: '[Cron notification from "nightly"]\nSweep.', cls: 'msg msg-queued', meta: { queueId: 'q2', kind: 'cron_notification' } }
    const app: ChatMessage = { role: 'queued', content: 'clicked', cls: 'msg msg-queued', meta: { queueId: 'q3', kind: 'mcp_app_message', appLabel: 'demo' } }
    const mine = queuedRow('q4', 'my own message', 's4')
    const all = [user('2026-10-14T08:00:00Z', 'first'), cron, hydrated, app, mine]
    expect(withQueuedAsBubbles(all, [cron, hydrated, app, mine]).map(m => [m.role, m.content])).toEqual([
      ['user', 'first'],
      ['user', 'my own message'],
    ])
  })

  it('hands the same array back when nothing is queued', () => {
    const all = [user('2026-10-14T08:00:00Z')]
    expect(withQueuedAsBubbles(all, [])).toBe(all)
  })
})

describe('awaitingCrewmateReply', () => {
  const sent = (meta: Record<string, unknown> = {}): ChatMessage => ({ ...user('2026-10-14T08:00:00Z', 'ping'), meta: { sendId: 's1', ...meta } })

  it('waits from the send until the mate answers', () => {
    expect(awaitingCrewmateReply([sent({ optimistic: true })], 's1')).toBe(true)
    expect(awaitingCrewmateReply([sent(), tool('2026-10-14T08:00:01Z')], 's1')).toBe(true)
    expect(awaitingCrewmateReply([sent(), said('2026-10-14T08:00:02Z')], 's1')).toBe(false)
  })

  it('waits while the send is parked in the queue, behind an earlier reply', () => {
    const q: ChatMessage = { role: 'queued', content: 'ping', cls: '', meta: { queueId: 'q1', sendId: 's1' } }
    expect(awaitingCrewmateReply([said('2026-10-14T07:59:00Z'), q], 's1')).toBe(true)
  })

  it('a quiet end, an error, a stop card or a pending approval ends the wait', () => {
    const quiet: ChatMessage = { role: 'assistant', content: '\u200B', cls: '' }
    const error: ChatMessage = { role: 'error', content: 'failed', cls: '' }
    const stop: ChatMessage = { role: 'system', content: '', cls: '', kind: 'stop_event', meta: { kind: 'stop_event' } }
    const ask: ChatMessage = { role: 'permission', content: 'allow?', cls: '', meta: { approval_id: 'a1' } }
    for (const row of [quiet, error, stop, ask]) expect(awaitingCrewmateReply([sent(), row], 's1')).toBe(false)
  })

  it('a pending transient-retry link keeps the wait; the give-up or the retried answer ends it', () => {
    // The crewmate chat hides the pending "retrying…" / "resuming…" cards
    // (isCrewmateChatRow), so the typing bubble is the person's only sign the
    // re-queued turn is still coming. Fails if a pending link ends the wait
    // like any error row, which leaves the chat blank until the retry answers.
    const retrying: ChatMessage = { role: 'error', content: '⟳ Backend hiccup — retrying…', cls: '', meta: { kind: 'transient_retry', notice: 'transient_retrying' } }
    const resuming: ChatMessage = { role: 'error', content: '⟳ Backend hiccup — resuming…', cls: '', meta: { kind: 'transient_retry', notice: 'transient_resuming' } }
    const giveUp: ChatMessage = { role: 'error', content: '⟳ Backend hiccup — please retry.', cls: '', meta: { notice: 'transient_give_up' } }
    expect(awaitingCrewmateReply([sent(), retrying], 's1')).toBe(true)
    expect(awaitingCrewmateReply([sent(), retrying, resuming], 's1')).toBe(true)
    expect(awaitingCrewmateReply([sent(), retrying, giveUp], 's1')).toBe(false)
    expect(awaitingCrewmateReply([sent(), retrying, said('2026-10-14T08:00:03Z')], 's1')).toBe(false)
  })

  it('waits on nothing for a dropped send, a send in doubt or no send', () => {
    expect(awaitingCrewmateReply([said('2026-10-14T08:00:02Z')], 's1')).toBe(false)
    expect(awaitingCrewmateReply([sent({ optimistic: true, deliveryUnconfirmed: true })], 's1')).toBe(false)
    expect(awaitingCrewmateReply([sent()], undefined)).toBe(false)
  })
})

const pinnedRow = (ts: string, status: string): ChatMessage => ({
  role: 'card', content: 'x', cls: 'msg msg-card', ts,
  meta: { kind: 'pinned_memory_notice', card: { surface: 'pinned', id: 'p1', slot: 'chat-1', text: 'reply in Chinese', status } },
})

describe.each(['pinned', 'unpinned'])("a memory the bot %s in its own chat", status => {
  it('is drawn, as a saved lesson is', () => {
    const rows = [user(at('2026-12-03T10:00:00Z')), said(at('2026-12-03T10:00:05Z')), pinnedRow(at('2026-12-03T10:00:06Z'), status)]
    expect(filterCrewmateChat(rows)).toEqual(rows)
  })

  it('answers a waiting send, as a saved lesson does', () => {
    const sent: ChatMessage = { ...user(at('2026-12-03T10:00:00Z')), meta: { sendId: 's1' } }
    expect(awaitingCrewmateReply([sent, pinnedRow(at('2026-12-03T10:00:01Z'), status)], 's1')).toBe(false)
  })
})

describe.each(['deleted', 'replaced', 'expired'])("a pinned-memory notice (%s) in a bot's own chat", status => {
  const pinned = (ts: string): ChatMessage => pinnedRow(ts, status)

  it('is not drawn, like the notice it replaced', () => {
    const rows = [user(at('2026-12-03T10:00:00Z')), said(at('2026-12-03T10:00:05Z')), pinned(at('2026-12-03T10:00:06Z'))]
    expect(isCrewmateChatRow(pinned(at('2026-12-03T10:00:06Z')))).toBe(false)
    expect(filterCrewmateChat(rows)).toEqual(rows.slice(0, 2))
  })

  it('does not join a run', () => {
    const rows = [user(at('2026-12-03T10:00:00Z')), said(at('2026-12-03T10:00:05Z')), pinned(at('2026-12-03T10:00:06Z'))]
    expect(crewmateRunPosition(rows, 1)).toBe('single')
  })

  it('does not answer a waiting send', () => {
    const sent: ChatMessage = { ...user(at('2026-12-03T10:00:00Z')), meta: { sendId: 's1' } }
    expect(awaitingCrewmateReply([sent, pinned(at('2026-12-03T10:00:01Z'))], 's1')).toBe(true)
  })
})

describe('the retries of a program wake that failed', () => {
  const FAILED = 'program_wake_failed'
  const error = (notice: string, more: Partial<ChatMessage> = {}): ChatMessage =>
    ({ role: 'error', content: notice, cls: 'msg msg-err', ts: '', ...more, meta: { ...(notice.includes(' ') ? {} : { notice }), ...more.meta } })
  const live = (notice: string) => error(notice, { kind: 'transient_retry' })
  const reloaded = (notice: string) => error(notice, { meta: { kind: 'transient_retry' } })
  const inject = (injectKind: string): ChatMessage => ({ role: 'inject', content: 'go on', cls: '', ts: '', meta: { injectKind } })
  const stopCard: ChatMessage = { role: 'system', content: 'Stopped', cls: '', ts: '', meta: { kind: 'stop_event' } }
  const browse: ChatMessage = { role: 'tool', content: 'x', cls: '', ts: '', meta: { tool_name: 'browser', tool_call_id: 'b1' } }
  /** What each of the chat's two filters keeps of the red rows. */
  const red = (rows: ChatMessage[]) => {
    const kept = filterCrewmateChat(rows).filter(m => m.role === 'error').map(m => m.content)
    const withCard = filterCrewmateChatWithLiveCards([browse, ...rows])
    expect(withCard[0].role).toBe(CREWMATE_BROWSER_ROLE)
    expect(withCard.filter(m => m.role === 'error').map(m => m.content)).toEqual(kept)
    return kept
  }

  // Every row the gateway writes in red while it says the turn goes on.
  it.each([
    'connection_lost_retrying',
    'session_busy_retrying',
    'turn_stalled_recovering',
    'tool_stalled_recovering',
    'session_reconnecting',
    'credentials_reloading',
    'sign_in_renewed_retrying',
    'reasoning_mismatch_rebuilding',
    'image_history_restarting',
    'context_overflow_removing_images',
    'context_overflow_compacting',
    'conversation_rejected_restarting',
    'compaction_retrying',
    'content filter', // the retry on another model has words and no token
  ])('drops %s above the failure line, live and after a reload', notice => {
    for (const row of [live, reloaded]) {
      expect(red([row(notice), error(FAILED)])).toEqual([FAILED])
      expect(red([row(notice)])).toEqual([notice])
    }
  })

  it('reads past the rows of the wake itself, to a retry that ran and failed too', () => {
    const rows = [reloaded('turn_stalled_recovering'), inject('recovery'), tool(''), reloaded('connection_lost_retrying'), error(FAILED)]
    expect(red(rows)).toEqual([FAILED])
  })

  it.each<[string, ChatMessage]>([
    ['a reply', said('')],
    ['a quiet turn', said('', '\u200B')],
    ["the person's message", user('')],
    ['a stop card', stopCard],
    ['another failure', error('connection_lost_give_up')],
    ['a wake of another kind', inject('cron')],
  ])('keeps the retry of a turn before %s', (_name, border) => {
    const kept = red([reloaded('connection_lost_retrying'), border, reloaded('session_busy_retrying'), error(FAILED)])
    expect(kept[0]).toBe('connection_lost_retrying')
    expect(kept).not.toContain('session_busy_retrying')
  })

  it('keeps a retry below the failure line', () => {
    expect(red([error(FAILED), reloaded('connection_lost_retrying')])).toEqual([FAILED, 'connection_lost_retrying'])
  })
})
