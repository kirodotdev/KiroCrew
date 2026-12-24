import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, renderHook, screen, within } from '@testing-library/react'
import '../i18n/all'

import ChatMessageList from '../app-sdk/ChatMessageList'
import { isProvisionalRow } from '../chat-core/transcript/caughtUpMarker'
import { api } from '../api/client'
import { withAgentCardRows, crewmateLiveCardRenderers, filterCrewmateChatWithLiveCards, CREWMATE_AGENT_ROLE, CREWMATE_COMPUTER_USE_ROLE } from '../components/chat/crewmateLiveCards'
import { browserLiveStore } from '../hooks/useBrowserLive'
import { useShows, useTurnRelayedPicture } from '../hooks/useComputerUseFrame'
import { computerUseLiveStore } from '../hooks/useComputerUseLive'
import { encodeLiveFrame } from '../live/liveFrame'
import { applyRunningState, createTurnGrouper, groupDisplayItems } from '../pages/chat/groupDisplayItems'
import { placeLiveCards, turnHoldsCall, useDrivingRuns, useForgetGoneRuns, useTurnLive } from '../pages/chat/turnLiveCards'
import type { DrivingRun } from '../types/drivingRun'
import type { DisplayItem } from '../pages/chat/types'
import { isComputerUseToolMessage } from '../pages/chat/ComputerUseLiveCard'
import { clearSubagentsForSnapshot, clearTerminalSubagents, setActiveSlot, sseSubagentComputerUse, sseSubagentDone, sseSubagentSnapshot, sseSubagentSpawn, subagentReplayDone } from '../store/chatSlice'
import { sseSlotPatch } from '../store/dashboardSlice'
import { answerRejectedMessage } from '../utils/questionAnswers'
import type { ChatMessage } from '../types'
import { createTestStore, renderHookWithProviders, renderWithProviders } from './helpers'

/**
 * The live cards a turn draws beyond its own rows: the one a steer must not end, and the
 * ones of the windows the chat's sub-agents drive.
 */

const CHAT = 'chat-1'
const T0 = 1_780_000_000

const user = (at: number, meta: Record<string, unknown> = {}): ChatMessage => ({ role: 'user', content: `ask ${at}`, cls: '', ts: String(T0 + at), meta })
const reply = (at: number, ended = false): ChatMessage => ({ role: 'assistant', content: `reply ${at}`, cls: '', ts: String(T0 + at), ...(ended ? { meta: { turn_stats: { credits: 1 } } } : {}) })
const tool = (at: number, name: string, output?: string): ChatMessage => ({ role: 'tool', content: `🔧 ${name}`, cls: '', ts: String(T0 + at), meta: { tool_call_id: `tc-${at}`, tool_name: name, ...(output ? { output } : {}) } })
const launch = (at: number, ...ids: string[]) => tool(at, 'spawn_run', `Spawned ${ids.length} subagent(s).\n${ids.map(id => `  ${id}: fill in the sheet`).join('\n')}\n`)
const steer = (at: number) => user(at, { steer: true })
/** A run that started at `at`, under the row written at that whole second. */
const run = (id: string, at: number, over: Partial<DrivingRun> = {}): DrivingRun => ({ id, session: `subagent:${id}`, name: `Agent ${id}`, since: (T0 + at + 1) * 1000, started: (T0 + at) * 1000, row: { mid: '', ts: String(T0 + Math.floor(at)) }, running: true, ...over })

const rows = (messages: ChatMessage[], running = true) => applyRunningState(groupDisplayItems(messages), running)
/** Which display item, by its position, carries what. */
function placed(messages: ChatMessage[], { running = true, runs = [] as DrivingRun[] } = {}) {
  const items = rows(messages, running)
  const map = placeLiveCards(items, running, runs)
  return Array.from(map, ([item, live]) => ({
    at: items.indexOf(item),
    ...(live.desktopHeld ? { desktop: true } : {}),
    ...(live.desktopCards ? { desktopFrom: live.desktopCards.map(card => card.anchor.key.split('@')[0]).join(' ') } : {}),
    ...(live.runs.length ? { runs: live.runs.map(r => r.id) } : {}),
  })).sort((a, b) => a.at - b.at)
}

describe('a message sent into a running turn', () => {
  it('keeps the card of the part above it, until the part below makes a call of its own', () => {
    const above = [user(0), tool(1, 'computer_get_state'), tool(2, 'shell')]
    // Nothing below yet: the message itself is the last row.
    expect(placed([...above, steer(3)])).toEqual([{ at: 1, desktop: true }])
    // Other work below holds nothing of its own.
    expect(placed([...above, steer(3), tool(4, 'shell')])).toEqual([{ at: 1, desktop: true }])
    expect(placed([...above, steer(3), tool(4, 'computer_click')])).toEqual([])
  })

  it('holds the newest part with a call over several messages', () => {
    const parts = [user(0), tool(1, 'computer_click'), steer(2), tool(3, 'computer_click'), steer(4), tool(5, 'shell'), steer(6)]
    expect(placed(parts)).toEqual([{ at: 3, desktop: true }])
  })

  it('holds nothing once the work is over', () => {
    expect(placed([user(0), tool(1, 'computer_click'), steer(2), reply(3, true)], { running: false })).toEqual([])
  })

  it('never reaches a turn that ended before the running one', () => {
    const done = [user(0), tool(1, 'computer_click'), reply(2, true)]
    expect(placed([...done, user(3), tool(4, 'shell')])).toEqual([])
    // One that ended with no reply, as a stopped turn does: the new prompt is where the work began.
    expect(placed([user(0), tool(1, 'computer_click'), user(3), tool(4, 'shell')])).toEqual([])
    // A message parked behind that turn, and the turn it opened once that one ended.
    expect(placed([...done, user(3, { queuedEntryId: 'q1' }), tool(4, 'shell')])).toEqual([])
    expect(placed([...done, user(3), tool(4, 'shell'), steer(5), tool(6, 'shell')])).toEqual([])
  })
})

describe('a message parked behind a turn that ended with no reply', () => {
  const parked = user(3, { queuedEntryId: 'q1' })
  const stop = (at: number, state: string): ChatMessage => ({ role: 'system', content: '', cls: '', ts: String(T0 + at), kind: 'stop_event', meta: { kind: 'stop_event', state } })
  const error = (at: number, kind?: string): ChatMessage => ({ role: 'error', content: 'failed', cls: 'msg msg-err', ts: String(T0 + at), ...(kind ? { meta: { kind } } : {}) })
  const above = [user(0), tool(1, 'computer_click'), tool(2, 'browser')]
  const recovery: ChatMessage = { role: 'inject', content: 'resume', cls: '', ts: String(T0 + 6), meta: { injectKind: 'recovery' } }
  const held = [{ at: 1, desktop: true }]

  it.each(['stopped', 'force_stopped', 'stop_failed_reset'])('leaves that turn\'s cards ended (%s)', state => {
    expect(placed([...above, parked])).toEqual(held)
    expect(placed([...above, parked, stop(4, state)])).toEqual([])
    expect(placed([...above, parked, stop(4, state), tool(5, 'shell'), reply(6)])).toEqual([])
    // The Stop pressed first, the message sent while it settled.
    expect(placed([...above, stop(2.5, state), parked, tool(5, 'shell')])).toEqual([])
  })

  it('leaves them running under a Stop that did not end it', () => {
    for (const state of ['stopping', 'stop_declined_compacting']) {
      expect(placed([...above, parked, stop(4, state), tool(5, 'shell')])).toEqual(held)
    }
  })

  // Some of what the gateway and the page put beside an error row's text. None of it says
  // whether the turn ended.
  const ERRORS: [string, ChatMessage][] = [
    ['a failure', error(4)],
    ['a retry the gateway queued', error(4, 'transient_retry')],
    ['a call the host declined', { ...error(4), meta: { host_decline_cause: 'policy' } }],
    ['a start that lost something', error(4, 'hidden_scratch_cwd')],
    ['a turn over its limit', { ...error(4), meta: { kind: 'turn_timeout', notice: 'turn_timeout' } }],
    ['a stuck session', { ...error(4), meta: { notice: 'session_stuck' } }],
    ['the page: a message that was not sent', { role: 'error', content: 'Send failed', cls: '' }],
    ['the page: an answer that was refused', answerRejectedMessage([{ question: 'Which?' }])],
  ]
  it.each(ERRORS)('reads no end in an error row itself, only in the gateway\'s mark (%s)', (_what, row) => {
    expect(placed([...above, parked, row, tool(5, 'shell')])).toEqual(held)
    expect(placed([...above, parked, { ...row, meta: { ...row.meta, turn_end: true } }, tool(5, 'shell')])).toEqual([])
  })

  it('reads the mark on whatever row was the turn\'s last', () => {
    const mark = (m: ChatMessage) => ({ ...m, meta: { ...m.meta, turn_end: true } })
    expect(placed([user(0), tool(1, 'browser'), mark(tool(2, 'computer_click')), parked, tool(4, 'shell')])).toEqual([])
    expect(placed([...above, mark(parked), tool(4, 'shell')])).toEqual([])
    // The parked turn's own call, with a message sent into it.
    expect(placed([...above, mark(parked), tool(4, 'computer_click'), steer(5)])).toEqual([{ at: 3, desktop: true }])
  })

  it('lets a recovery pass one end alone, in rows from before the gateway marked them', () => {
    // The second turn was cut and resumed; the first had ended, with a call of its own.
    const old = [user(0), tool(1, 'computer_click'), reply(2, true), parked, tool(4, 'shell'), reply(5, true), recovery, tool(7, 'shell')]
    expect(placed(old)).toEqual([])
  })

  it('ends a trailing turn\'s card with the turn, also while the slot runs again', async () => {
    // A turn the agent or a schedule started shows no row before its first.
    const finished = { ...reply(2, true), meta: { turn_stats: { credits: 1 }, turn_end: true } }
    renderWithProviders(list([user(0), tool(1, 'computer_click'), finished]))
    await settle()
    expect(posts).toEqual([])
    expect(cards()).toEqual([])
  })

  it('goes by the reply that ended it when there is one, wherever the row stands', () => {
    expect(placed([...above, parked, reply(4, true), tool(5, 'shell')])).toEqual([])
    // The parked message's own turn drives a window, and a message is sent into it.
    const own = [...above, parked, reply(4, true), tool(5, 'computer_click'), steer(6)]
    expect(placed(own)).toEqual([{ at: 3, desktop: true }])
  })

  it('has a card of its own in a crewmate\'s chat, and the stopped turn\'s has ended', () => {
    const over = (messages: ChatMessage[]) => filterCrewmateChatWithLiveCards(messages)
      .filter(m => m.role === CREWMATE_COMPUTER_USE_ROLE).map(m => [m.meta?.tool_call_id, m.meta?.cardTurnOver === true])
    // The message waits in its own row, or as a steer the stopped turn never took.
    for (const waiting of [parked, steer(3)]) {
      expect(over([...above, waiting, stop(4, 'stopping')])).toEqual([['tc-1', false]])
      expect(over([...above, waiting, stop(4, 'stopped')])).toEqual([['tc-1', true]])
      expect(over([...above, waiting, stop(4, 'stopped'), tool(5, 'computer_click')])).toEqual([['tc-1', true], ['tc-5', false]])
      const failed = { ...error(4), meta: { turn_end: true } }
      expect(over([...above, waiting, failed, tool(5, 'computer_click')])).toEqual([['tc-1', true], ['tc-5', false]])
      for (const [, row] of ERRORS) expect(over([...above, waiting, row, tool(5, 'computer_click')])).toEqual([['tc-1', false]])
    }
  })

  it('keeps one card in a crewmate\'s chat for a turn taken up again after a lost connection', () => {
    const over = (messages: ChatMessage[]) => filterCrewmateChatWithLiveCards(messages)
      .filter(m => m.role === CREWMATE_COMPUTER_USE_ROLE).map(m => [m.meta?.tool_call_id, m.meta?.cardTurnOver === true])
    const lost = { ...error(5), meta: { kind: 'transient_retry', notice: 'connection_lost_retrying' } }
    // With what it had said kept as a reply with its footer, and with nothing said.
    for (const said of [[reply(4, true)], []]) {
      const cut = [...above, ...said, lost]
      expect(over([...cut, recovery])).toEqual([['tc-1', false]])
      expect(over([...cut, recovery, tool(7, 'computer_click')])).toEqual([['tc-1', false]])
      expect(over([...cut, recovery, tool(7, 'computer_click'), reply(8, true)])).toEqual([['tc-1', true]])
      // The person wrote instead: that is new work.
      expect(over([...cut, user(6), tool(7, 'computer_click')])).toEqual([['tc-1', true], ['tc-7', false]])
    }
    // A turn that made no call of its own takes the card of none before it.
    expect(over([...above, reply(4, true), user(5), lost, recovery, tool(7, 'computer_click')])).toEqual([['tc-1', true], ['tc-7', false]])
  })

  it('takes a turn the runner resumed for the same one', () => {
    const cut = [...above, steer(3), reply(4, true), error(5), recovery, tool(7, 'shell')]
    expect(placed(cut)).toEqual(held)
  })
})

/**
 * Every order of rows a gateway can write, up to `LENGTH`, against a model that knows whose
 * turn each row is. The page has only the rows; the model is never told how it reads them.
 */
describe('whose card runs, for every order of rows', () => {
  const LENGTH = 7
  /** What the gateway does, and the row it leaves. */
  const MOVES = ['opener', 'parked', 'steer', 'call', 'tool', 'error', 'reply', 'cut', 'recovery', 'stop', 'fail', 'end'] as const
  type Move = typeof MOVES[number]
  interface World {
    rows: ChatMessage[]
    /** The turn each row belongs to: a parked message's is its own, which starts later. */
    turnOf: number[]
    /** The turn that runs, or null; the turns that wait, oldest first; the last one named. */
    now: number | null
    waiting: number[]
    last: number
    /** The running turn was cut short and its own recovery is all that may come next. */
    cut: boolean
  }

  /** `world` after `move`, or null where the gateway cannot do that. */
  function step(world: World, move: Move): World | null {
    const at = world.rows.length
    const { now } = world
    const put = (row: ChatMessage, turn: number, over: Partial<World> = {}): World =>
      ({ ...world, rows: [...world.rows, row], turnOf: [...world.turnOf, turn], ...over })
    const marked = (row: ChatMessage) => ({ ...row, meta: { ...row.meta, turn_end: true } })
    // The turn is over for good: the message that waited longest has its turn at once.
    const over = { now: world.waiting[0] ?? null, waiting: world.waiting.slice(1), cut: false }
    if (move === 'opener') return now === null ? put(user(at), world.last + 1, { now: world.last + 1, last: world.last + 1 }) : null
    if (now === null) return null
    if (move === 'parked') return put(user(at, { queuedEntryId: `q${at}` }), world.last + 1, { waiting: [...world.waiting, world.last + 1], last: world.last + 1 })
    if (move === 'recovery') {
      const lost = world.rows[at - 1]?.role === 'error' && world.turnOf[at - 1] === now
      return world.cut || lost ? put({ role: 'inject', content: 'resume', cls: '', ts: String(T0 + at), meta: { injectKind: 'recovery' } }, now, { cut: false }) : null
    }
    if (move === 'error') return put({ role: 'error', content: 'failed', cls: 'msg msg-err', ts: String(T0 + at) }, now)
    if (world.cut) return null
    switch (move) {
      case 'steer': return put(steer(at), now)
      case 'call': return put(tool(at, 'computer_click'), now)
      case 'tool': return put(tool(at, 'shell'), now)
      case 'reply': return put(marked(reply(at, true)), now, over)
      case 'cut': return put(reply(at, true), now, { cut: true })
      case 'fail': return put(marked({ role: 'error', content: 'failed', cls: 'msg msg-err', ts: String(T0 + at) }), now, over)
      case 'stop': return put({ role: 'system', content: '', cls: '', ts: String(T0 + at), kind: 'stop_event', meta: { kind: 'stop_event', state: 'stopped' } }, now, over)
      // The turn ends with no row of its own: the mark goes on the newest one, whosever it is.
      case 'end': return world.rows[at - 1].meta?.turn_end ? null : { ...world, ...over, rows: [...world.rows.slice(0, -1), marked(world.rows[at - 1])] }
    }
  }

  function* worlds(world: World, left: number): Generator<World> {
    if (world.rows.length) yield world
    if (left === 0) return
    for (const move of MOVES) {
      const next = step(world, move)
      if (next) yield* worlds(next, left - 1)
    }
  }

  const said = (world: World) => world.rows.map((m, i) => `${world.turnOf[i]}:${m.meta?.injectKind ?? m.meta?.tool_name ?? (m.meta?.steer ? 'steer' : m.meta?.queuedEntryId ? 'parked' : m.kind ?? m.role)}${m.meta?.turn_stats ? '+footer' : ''}${m.meta?.turn_end ? '+mark' : ''}`).join(' ')

  it('is the running turn\'s newest call, and no other turn\'s, on the page and in a crewmate\'s chat', () => {
    let count = 0
    const wrong: string[] = []
    for (const world of worlds({ rows: [], turnOf: [], now: null, waiting: [], last: 0, cut: false }, LENGTH)) {
      count += 1
      const { rows: list, turnOf, now, cut } = world
      const calls = list.flatMap((m, i) => (m.meta?.tool_name === 'computer_click' ? [i] : []))
      // Cut short, a turn reads as over until its recovery is written.
      const mine = now === null || cut ? [] : calls.filter(i => turnOf[i] === now)

      const items = rows(list, now !== null)
      const held = placeLiveCards(items, now !== null, [])
      const runs = items.flatMap((item, i) => (item.kind === 'turn' && item.items.some(it => it.kind === 'single' && it.msg.meta?.tool_name === 'computer_click')
        && (held.get(item)?.desktopHeld || (!item.complete && turnHoldsCall(item.items, isComputerUseToolMessage))) ? [i] : []))
      const newest = mine.length ? list[mine[mine.length - 1]].meta?.tool_call_id : null
      const holder = items.findIndex(item => item.kind === 'turn' && item.items.some(it => it.kind === 'single' && it.msg.meta?.tool_call_id === newest))
      if (JSON.stringify(runs) !== JSON.stringify(newest ? [holder] : [])) wrong.push(`page ${runs} ${said(world)}`)

      // A crewmate's chat: one card for each turn that made a call, at its first one.
      const shown = filterCrewmateChatWithLiveCards(list).filter(m => m.role === CREWMATE_COMPUTER_USE_ROLE)
      const firsts = [...new Set(calls.map(i => turnOf[i]))].map(turn => list[calls.find(i => turnOf[i] === turn)!].meta?.tool_call_id)
      const live = now === null ? [] : shown.filter(m => !m.meta?.cardTurnOver).map(m => m.meta?.tool_call_id)
      if (JSON.stringify(shown.map(m => m.meta?.tool_call_id)) !== JSON.stringify(firsts)) wrong.push(`cards ${said(world)}`)
      if (JSON.stringify(live) !== JSON.stringify(mine.length ? [list[mine[0]].meta?.tool_call_id] : [])) wrong.push(`crewmate ${live} ${said(world)}`)
    }
    expect(wrong.slice(0, 12)).toEqual([])
    expect(count).toBeGreaterThan(100_000)
  })
})

describe('a sub-agent that drives a window', () => {
  it('has its card in the turn whose launch row names it, also when it started later', () => {
    const messages = [user(0), launch(1, 'aa11', 'bb22'), reply(2, true), user(10), tool(11, 'shell')]
    expect(placed(messages, { runs: [run('aa11', 1.5), run('bb22', 11)] })).toEqual([{ at: 1, runs: ['aa11', 'bb22'] }])
  })

  it('stands under the row the gateway stamped when no row names it, whatever its start', () => {
    const messages = [user(0), launch(1, 'aa11'), reply(2, true), user(10), tool(11, 'shell'), tool(12, 'read')]
    expect(placed(messages, { runs: [run('cc33', 11)] })).toEqual([{ at: 3, runs: ['cc33'] }])
    expect(placed(messages, { runs: [run('cc33', 11, { started: (T0 + 99) * 1000 })] })).toEqual([{ at: 3, runs: ['cc33'] }])
    // A run stamped on the prompt keeps to it, over the turn below.
    expect(placed(messages, { runs: [run('cc33', 10)] })).toEqual([{ at: 2, runs: ['cc33'] }])
    // A lone reply is no turn of its own: a run retried from there stands under it.
    expect(placed([...messages, reply(12, true), user(20), reply(21, true)], { runs: [run('cc33', 21)] })).toEqual([{ at: 5, runs: ['cc33'] }])
    // By the row's id once it has one, which two rows of one moment do not share.
    const ids = messages.map((m, i) => ({ ...m, ts: String(T0), meta: { ...m.meta, mid: `m${i}` } }))
    expect(placed(ids, { runs: [run('cc33', 0, { row: { mid: 'm1', ts: String(T0) } })] })).toEqual([{ at: 1, runs: ['cc33'] }])
  })

  it('stays on the lone reply it was started from when a background turn starts below', () => {
    const wake: ChatMessage = { ...reply(9), meta: { turn_stats: { credits: 1 } } }
    const item = (kind: 'turn' | 'single', msgs: ChatMessage[], more = {}) => (kind === 'single' ? { kind, msg: msgs[0], idx: 0 } : { kind, items: msgs.map((msg, idx) => ({ kind: 'single', msg, idx })), complete: true, ...more }) as DisplayItem
    const at = (items: DisplayItem[]) => Array.from(placeLiveCards(items, false, [run('aa11', 2)]).keys()).map(i => items.indexOf(i))
    expect(at([item('single', [reply(2, true)]), item('turn', [tool(8, 'shell'), wake], { wake: { kind: 'job' } })])).toEqual([0])
    expect(at([item('single', [reply(2, true)]), item('turn', [tool(8, 'shell'), wake])])).toEqual([0])
    expect(at([item('single', [user(2)]), item('turn', [tool(8, 'shell'), wake])])).toEqual([0])
    expect(at([item('single', [user(2)]), item('turn', [tool(8, 'shell'), wake], { wake: { kind: 'job' } })])).toEqual([0])
  })

  it('goes beside the run above it when nested, however late it started', () => {
    const messages = [user(0), launch(1, 'aa11'), reply(2, true), user(10), tool(11, 'shell')]
    expect(placed(messages, { runs: [run('cc33', 11, { top: 'aa11' })] })).toEqual([{ at: 1, runs: ['cc33'] }])
  })

  it('has none when its row is not here: not loaded, or removed by an edit, which a refusal undoes', () => {
    const messages = [user(0), tool(1, 'shell'), reply(2, true), user(10), tool(11, 'browser'), reply(12, true)]
    const runs = [run('aa11', 11)]
    expect(placed(messages, { runs }).at(-1)).toEqual({ at: 3, runs: ['aa11'] })
    expect(placed(messages.slice(0, 3), { runs })).toEqual([])
    expect(placed(messages.slice(5), { runs })).toEqual([])
    expect(placed(messages, { runs }).at(-1)).toEqual({ at: 3, runs: ['aa11'] })
    expect(placed(messages, { runs: [{ ...runs[0], row: undefined }] })).toEqual([])
  })

  it('stays where it is when a message is sent into the turn', () => {
    const messages = [user(0), launch(1, 'aa11'), steer(3), tool(4, 'shell')]
    expect(placed(messages, { runs: [run('aa11', 1.5)] })).toEqual([{ at: 1, runs: ['aa11'] }])
  })
})

describe('useTurnLive', () => {
  it('keeps its lookup and records through a flush that only grew the tail', () => {
    const head = [user(0), launch(1, 'aa11'), steer(2)]
    const runs = [run('aa11', 1.5)]
    // As the list hosts group: a settled turn keeps its object.
    const group = createTurnGrouper()
    const grow = (messages: ChatMessage[]) => applyRunningState(group(messages), true)
    const first = grow([...head, reply(3)])
    const { result, rerender } = renderHook(({ items }: { items: DisplayItem[] }) => useTurnLive(items, true, runs), { initialProps: { items: first } })
    const lookup = result.current
    const record = result.current(first[1])
    expect(record?.runs.map(r => r.id)).toEqual(['aa11'])
    const second = grow([...head, reply(3), reply(4)])
    rerender({ items: second })
    expect(second[1]).toBe(first[1])
    expect(result.current).toBe(lookup)
    // Earlier rows land: every turn is a new object, and says the same.
    const landed = grow([user(-9), reply(-8, true), ...head, reply(3), reply(4)])
    rerender({ items: landed })
    expect(landed[3]).not.toBe(first[1])
    expect(result.current(landed[3])).toBe(record)
    // The lookup of an earlier render still answers for the rows it was made for.
    expect(lookup(first[1])).toBe(record)
  })
})

describe('the store', () => {
  const frame = { slot: CHAT, id: 'aa11', child_session: 'subagent:aa11', computer_use: { since: T0 + 5, started: T0 + 1 } }

  it('lists the chat\'s runs that drove a window, and only those of that chat', () => {
    const store = createTestStore()
    store.dispatch(sseSubagentSpawn({ slot: CHAT, id: 'aa11', task: 'fill in the sheet', agent: 'kirocrew', label: 'Budget' }))
    store.dispatch(sseSubagentSpawn({ slot: CHAT, id: 'bb22', task: 'read the mail', agent: 'kirocrew' }))
    store.dispatch(sseSubagentComputerUse(frame))
    const mine = renderHookWithProviders(() => useDrivingRuns(CHAT), { store })
    expect(mine.result.current).toEqual([run('aa11', 1, { name: 'Budget', since: (T0 + 5) * 1000, row: undefined })])
    expect(renderHookWithProviders(() => useDrivingRuns('chat-2'), { store }).result.current).toEqual([])
    const before = mine.result.current
    act(() => { store.dispatch(sseSubagentSpawn({ slot: CHAT, id: 'bb22', task: 'read the mail again', agent: 'kirocrew' })) })
    expect(mine.result.current).toBe(before)
    act(() => { store.dispatch(sseSubagentDone({ slot: CHAT, id: 'aa11', elapsed: 9, outcome: 'completed' })) })
    expect(mine.result.current.map(r => r.running)).toEqual([false])
  })

  it('takes it from the reconnect snapshot, and drops a malformed one', () => {
    const store = createTestStore()
    const snap = { id: 'aa11', slot: CHAT, task: 't', agent: 'a', streaming: '', last_tool: '', started: T0 + 1, child_session: 'subagent:aa11' }
    for (const bad of [undefined, null, 7, {}, { since: 'x', started: 1 }, { since: 0, started: T0 }, { since: T0 }]) {
      store.dispatch(sseSubagentSnapshot({ ...snap, computer_use: bad }))
      store.dispatch(sseSubagentComputerUse({ ...frame, id: 'zz99', computer_use: bad }))
    }
    expect(renderHookWithProviders(() => useDrivingRuns(CHAT), { store }).result.current).toEqual([])
    act(() => {
      store.dispatch(sseSubagentSnapshot({ ...snap, computer_use: frame.computer_use }))
      // A later snapshot of an older gateway, or a respawn frame, keeps what is known.
      store.dispatch(sseSubagentSnapshot({ ...snap, streaming: 'more' }))
      store.dispatch(sseSubagentSpawn({ slot: CHAT, id: 'aa11', task: 't', agent: 'a' }))
    })
    expect(renderHookWithProviders(() => useDrivingRuns(CHAT), { store }).result.current.map(r => r.id)).toEqual(['aa11'])
  })

  it.each([['the chat on screen', CHAT], ['another chat', 'chat-9']])('keeps an ended run\'s card once it is dismissed from the list (%s)', (_where, active) => {
    const store = createTestStore()
    store.dispatch(setActiveSlot(active))
    for (const id of ['aa11', 'bb22', 'cc33']) store.dispatch(sseSubagentSpawn({ slot: CHAT, id, task: `task ${id}`, agent: 'kirocrew' }))
    store.dispatch(sseSubagentComputerUse(frame))
    store.dispatch(sseSubagentComputerUse({ ...frame, id: 'cc33', child_session: 'subagent:cc33' }))
    for (const id of ['aa11', 'bb22']) store.dispatch(sseSubagentDone({ slot: CHAT, id, elapsed: 9, outcome: 'completed' }))
    const { result } = renderHookWithProviders(() => useDrivingRuns(CHAT), { store })
    const before = result.current
    expect(before.map(r => [r.id, r.running])).toEqual([['aa11', false], ['cc33', true]])
    act(() => { store.dispatch(clearTerminalSubagents({ slot: CHAT })) })
    const chat = store.getState().chat
    expect(Object.keys(active === CHAT ? chat.subagents : chat.slotActivity[CHAT].subagents)).toEqual(['cc33'])
    // The same record, so the card does not even redraw.
    expect(result.current).toBe(before)
    // What a run that drove nothing did is not kept, nor the text of one that did.
    expect(chat.drivenRuns).toEqual({ [CHAT]: { aa11: { id: 'aa11', task: 'task aa11', agent: 'kirocrew', label: undefined, childSession: 'subagent:aa11', computerUse: before[0] && { since: before[0].since, started: before[0].started } } } })
  })

  it('keeps it when a reconnect replay no longer names the run, as ended', () => {
    const store = createTestStore()
    store.dispatch(setActiveSlot(CHAT))
    store.dispatch(sseSubagentSpawn({ slot: CHAT, id: 'aa11', task: 'fill', agent: 'kirocrew' }))
    store.dispatch(sseSubagentComputerUse(frame))
    const { result } = renderHookWithProviders(() => useDrivingRuns(CHAT), { store })
    expect(result.current.map(r => r.running)).toEqual([true])
    act(() => { store.dispatch(clearSubagentsForSnapshot()); store.dispatch(subagentReplayDone()) })
    expect(store.getState().chat.subagents).toEqual({})
    expect(result.current.map(r => [r.id, r.running])).toEqual([['aa11', false]])
    // The gateway names it again: one card, from the list.
    act(() => { store.dispatch(sseSubagentSpawn({ slot: CHAT, id: 'aa11', task: 'fill', agent: 'kirocrew' })); store.dispatch(sseSubagentComputerUse(frame)) })
    expect(result.current.map(r => [r.id, r.running])).toEqual([['aa11', true]])
  })

  it('lets a dismissed run go once neither a row nor a picture is left to show it', () => {
    const store = createTestStore()
    store.dispatch(setActiveSlot(CHAT))
    const rowsHere = [user(0), { ...tool(1, 'shell'), meta: { ...tool(1, 'shell').meta, mid: 'm1' } }]
    for (const id of ['aa11', 'bb22', 'cc33']) {
      store.dispatch(sseSubagentSpawn({ slot: CHAT, id, task: 't', agent: 'kirocrew' }))
      store.dispatch(sseSubagentComputerUse({ ...frame, id, child_session: `subagent:${id}`, computer_use: { ...frame.computer_use, row: { mid: id === 'aa11' ? 'm1' : 'gone', ts: '' } } }))
    }
    // One of the two with no row still has its last screenshot.
    const shot = renderHookWithProviders(() => useTurnRelayedPicture('subagent:bb22', 'run:bb22', null, true, 'bb22'), { store })
    act(() => { window.dispatchEvent(new CustomEvent('kirocrew-computer-use-frame', { detail: { data: 'Q0hBVA==', format: 'jpeg', session_key: 'subagent:bb22', run: 'bb22', app: 'Sheet' } })) })
    let messages = rowsHere
    const { rerender } = renderHookWithProviders(() => useForgetGoneRuns(CHAT, useDrivingRuns(CHAT), messages), { store })
    act(() => {
      for (const id of ['aa11', 'bb22', 'cc33']) store.dispatch(sseSubagentDone({ slot: CHAT, id, elapsed: 9, outcome: 'completed' }))
      store.dispatch(clearTerminalSubagents({ slot: CHAT }))
    })
    const kept = () => Object.keys(store.getState().chat.drivenRuns?.[CHAT] ?? {})
    expect(kept()).toEqual(['aa11', 'bb22'])
    // An edit takes the row away, and its card with it.
    messages = rowsHere.slice(0, 1)
    rerender()
    expect(kept()).toEqual(['bb22'])
    shot.unmount()
  })

  it('lets it go with the chat', () => {
    const store = createTestStore()
    store.dispatch(sseSubagentComputerUse(frame))
    store.dispatch(sseSubagentDone({ slot: CHAT, id: 'aa11', elapsed: 9, outcome: 'completed' }))
    store.dispatch(clearTerminalSubagents({ slot: CHAT }))
    expect(store.getState().chat.drivenRuns).toHaveProperty(CHAT)
    store.dispatch(sseSlotPatch({ slots: [], removed: [CHAT] }))
    expect(store.getState().chat.drivenRuns).toEqual({})
  })

  it('keeps it for a chat named like an Object method, and lets it go with that chat', () => {
    const store = createTestStore()
    store.dispatch(setActiveSlot('toString'))
    store.dispatch(sseSubagentComputerUse({ ...frame, slot: 'toString' }))
    store.dispatch(sseSubagentDone({ slot: 'toString', id: 'aa11', elapsed: 9, outcome: 'completed' }))
    store.dispatch(clearTerminalSubagents({ slot: 'toString' }))
    expect(Object.keys(Object.prototype.toString)).toEqual([])
    expect(renderHookWithProviders(() => useDrivingRuns('toString'), { store }).result.current.map(r => r.id)).toEqual(['aa11'])
    // The chat switch writes other records of the same name onto the method.
    onTestFinished(() => { for (const key of Object.keys(Object.prototype.toString)) Reflect.deleteProperty(Object.prototype.toString, key) })
    act(() => { store.dispatch(setActiveSlot(CHAT)); store.dispatch(sseSlotPatch({ slots: [], removed: ['toString'] })) })
    expect(store.getState().chat.drivenRuns).toEqual({})
    expect(renderHookWithProviders(() => useDrivingRuns('toString'), { store }).result.current).toEqual([])
  })

  it('reads the chat on screen from its own map', () => {
    const store = createTestStore()
    store.dispatch(setActiveSlot(CHAT))
    store.dispatch(sseSubagentComputerUse(frame))
    expect(renderHookWithProviders(() => useDrivingRuns(CHAT), { store }).result.current.map(r => r.id)).toEqual(['aa11'])
  })
})

// ── the cards in a real list ──

let posts: unknown[][]
let acks: unknown[][]
beforeEach(() => {
  computerUseLiveStore.__resetForTests()
  browserLiveStore.__resetForTests()
  posts = []
  acks = []
  vi.stubGlobal('IntersectionObserver', undefined)
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage: vi.fn() } as unknown as CanvasRenderingContext2D)
  vi.stubGlobal('createImageBitmap', vi.fn(async () => ({ close: vi.fn() })))
  vi.spyOn(api, 'computerUseLiveVisibility').mockImplementation(async (key, visible, _client, id) => {
    posts.push([key, visible, id])
    return { ok: true, session_key: id ? `subagent:${id}` : key, visible, heartbeat_s: 10 }
  })
  vi.spyOn(api, 'computerUseLiveAck').mockImplementation(async (...args) => {
    acks.push(args)
    return { ok: true, acked: true }
  })
})
afterEach(() => {
  computerUseLiveStore.__resetForTests()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

const settle = () => act(async () => { for (let i = 0; i < 20; i += 1) await Promise.resolve() })
/** One live frame of a session; a sub-agent's names its run, the session's first one's here. */
const paint = async (key: string, app: string, run = key.startsWith('subagent:') ? key.slice(9) : undefined) => {
  await act(async () => {
    computerUseLiveStore.applyBinary(encodeLiveFrame({ type: 'computer_use_live_frame', session_key: key, stream: `st-${app}`.slice(0, 16), seq: 1, w: 640, h: 400, app, run }, new Uint8Array([0xff, 0xd8, 1])))
  })
  await settle()
}
const cards = () => screen.queryAllByTestId('computer-use-live-card')
const list = (messages: ChatMessage[], runs: readonly DrivingRun[] = [], running = true) =>
  <ChatMessageList messages={messages} running={running} liveSessionKey={CHAT} drivingRuns={runs} />

describe('in a chat', () => {
  it('two sub-agents have two cards after the row that started them, each named and watched through the chat', async () => {
    const messages = [user(0), launch(1, 'aa11', 'bb22'), reply(3)]
    const { container } = renderWithProviders(list(messages, [run('aa11', 2), run('bb22', 2.1)]))
    await settle()
    expect(cards().map(c => c.getAttribute('aria-label'))).toEqual(['Sub-agent: Agent aa11', 'Sub-agent: Agent bb22'])
    expect(posts).toEqual([[CHAT, true, 'aa11'], [CHAT, true, 'bb22']])
    await paint('subagent:bb22', 'Notes')
    expect(cards().map(c => c.dataset.state)).toEqual(['waiting', 'live'])
    expect(acks).toEqual([[CHAT, 'st-Notes', 1, 'bb22']])
    expect(within(cards()[1]).getByTestId('cu-live-agent')).toHaveTextContent('Sub-agent: Agent bb22')
    expect(within(cards()[1]).getByTestId('cu-live-app')).toHaveTextContent('Notes')
    // Between the launch row and the reply under it.
    const text = container.textContent ?? ''
    expect(text.indexOf('Agent bb22')).toBeLessThan(text.indexOf('reply 3'))
  })

  it('a run retried from a lone reply, with no turn in the chat, has its card under that reply', async () => {
    const { container } = renderWithProviders(list([user(0), reply(1, true)], [run('aa11', 1)], false))
    await settle()
    expect(cards()).toHaveLength(1)
    expect(posts).toEqual([[CHAT, true, 'aa11']])
    const text = container.textContent ?? ''
    expect(text.indexOf('reply 1')).toBeLessThan(text.indexOf('Agent aa11'))
  })

  it('a run retried from a prompt keeps its one card, and its open full screen, as the chat\'s turn starts below', async () => {
    // The turn before, the prompt that waited behind it, and then that prompt's own turn, row by row.
    const before = [user(0), tool(1, 'shell'), user(2, { queuedEntryId: 'q1' }), reply(3, true)]
    const prompt = user(4, { queuedEntryId: 'q2' })
    const runs = [run('aa11', 4)]
    const view = renderWithProviders(list([...before, prompt], runs))
    await settle()
    await paint('subagent:aa11', 'Sheet')
    act(() => { within(cards()[0]).getByTestId('cu-live-expand').click() })
    await settle()
    const [card, sheet] = [cards()[0], screen.getByRole('dialog')]
    for (const own of [[tool(5, 'shell')], [tool(5, 'shell'), tool(6, 'computer_click')], [tool(5, 'shell'), reply(7, true)]]) {
      view.rerender(list([...before, prompt, ...own], runs))
      await settle()
      expect(screen.getByRole('dialog')).toBe(sheet)
      expect(cards().filter(c => c.getAttribute('aria-label') === 'Sub-agent: Agent aa11')).toEqual([card])
    }
    const text = view.container.textContent ?? ''
    expect(text.indexOf('ask 4')).toBeLessThan(text.indexOf('Agent aa11'))
    expect(text.indexOf('Agent aa11')).toBeLessThan(text.indexOf('reply 7'))
    view.unmount()
  })

  it('a card under a prompt shows while the pinned banner stands in for that prompt', async () => {
    const asked = user(0)
    renderWithProviders(<ChatMessageList messages={[asked]} running liveSessionKey={CHAT} drivingRuns={[run('aa11', 0)]} hiddenRow={{ ts: asked.ts, index: 0 }} />)
    await settle()
    expect(getComputedStyle(screen.getByText('ask 0')).visibility).toBe('hidden')
    expect(cards()).toHaveLength(1)
    expect(getComputedStyle(cards()[0]).visibility).toBe('visible')
  })

  it('a sub-agent\'s card outlives the turn that started it, and ends with the run', async () => {
    const messages = [user(0), launch(1, 'aa11'), reply(3, true)]
    const view = renderWithProviders(list(messages, [run('aa11', 2)], false))
    await settle()
    await paint('subagent:aa11', 'Sheet')
    expect(cards()[0].dataset.state).toBe('live')
    view.rerender(list(messages, [run('aa11', 2, { running: false })], false))
    await settle()
    expect(cards()[0].dataset.state).toBe('ended')
    expect(cards()[0]).toHaveTextContent('Sub-agent: Agent aa11')
    expect(posts.at(-1)).toEqual([CHAT, false, 'aa11'])
  })

  it('a run that took its picture and ended while its chat was off screen has its ended card there', async () => {
    const shot = (data: string, id: string) => window.dispatchEvent(new CustomEvent('kirocrew-computer-use-frame', { detail: { data, format: 'jpeg', session_key: 'subagent:aa11', run: id, app: 'Sheet', ts: T0 + 2 } }))
    act(() => { shot('Rk9STUVS', 'aa11'); shot('TkVYVA==', 'bb22') })
    const ended = { running: false, session: 'subagent:aa11' }
    const messages = [user(0), launch(1, 'aa11', 'bb22', 'cc33'), reply(3, true)]
    const runs = ['aa11', 'bb22', 'cc33'].map(id => run(id, 1, ended))
    renderWithProviders(list(messages, runs, false))
    await settle()
    // Each has its own picture; the third one took none, so it has no card.
    expect(cards().map(c => [c.getAttribute('aria-label'), c.dataset.state, c.querySelector('img')?.getAttribute('src')])).toEqual([
      ['Sub-agent: Agent aa11', 'ended', 'data:image/jpeg;base64,Rk9STUVS'],
      ['Sub-agent: Agent bb22', 'ended', 'data:image/jpeg;base64,TkVYVA=='],
    ])
    expect(withAgentCardRows(messages, runs)).toHaveLength(messages.length + 2)
    expect(posts).toEqual([])
  })

  it('shows a sub-agent\'s own relayed screenshots, and never the chat\'s', async () => {
    const relay = (session_key: string, data: string, run?: string) => window.dispatchEvent(new CustomEvent('kirocrew-computer-use-frame', { detail: { data, format: 'jpeg', session_key, run, app: 'Sheet', ts: T0 + 9 } }))
    renderWithProviders(list([user(0), launch(1, 'aa11'), tool(2, 'computer_click')], [run('aa11', 1.5, { name: '' })]))
    await settle()
    // `subagent_aa11` is a name a person may give a chat; its pictures are not the run's.
    await act(async () => { relay('dashboard:chat-1', 'Q0hBVA=='); relay('dashboard:subagent_aa11', 'T1RIRVI='); })
    const [child, own] = cards()
    expect(within(child).queryByTestId('cu-live-relayed')).toBeNull()
    expect(within(own).getByTestId('cu-live-relayed')).toHaveAttribute('src', 'data:image/jpeg;base64,Q0hBVA==')
    // One that names no run may be any run's of that session.
    await act(async () => { relay('subagent:aa11', 'T1RIRVI=') })
    expect(within(child).queryByTestId('cu-live-relayed')).toBeNull()
    await act(async () => { relay('subagent:aa11', 'Q0hJTEQ=', 'aa11') })
    expect(within(child).getByTestId('cu-live-relayed')).toHaveAttribute('src', 'data:image/jpeg;base64,Q0hJTEQ=')
    expect(child).toHaveAttribute('aria-label', 'Sub-agent')
  })
})

describe('a follow-up on the session of the run before it', () => {
  const shot = (data: string, run: string, ts: number) => act(async () => { window.dispatchEvent(new CustomEvent('kirocrew-computer-use-frame', { detail: { data, format: 'jpeg', session_key: 'subagent:aa11', run, app: 'Sheet', ts } })) })
  const src = (i: number) => within(cards()[i]).queryByTestId('cu-live-relayed')?.getAttribute('src') ?? cards()[i].querySelector('img')?.getAttribute('src') ?? null

  it('leaves that run\'s card its own last picture when the page missed its end', async () => {
    const messages = [user(0), launch(1, 'aa11'), reply(3, true)]
    const view = renderWithProviders(list(messages, [run('aa11', 2)], false))
    await settle()
    await shot('Rk9STUVS', 'aa11', T0 + 4)
    // The page reconnects: the follow-up's screenshot comes before the first run's end does.
    await shot('TkVYVA==', 'bb22', T0 + 20)
    expect(src(0)).toContain('Rk9STUVS')
    const next = run('bb22', 10, { session: 'subagent:aa11', row: { mid: '', ts: String(T0 + 3) } })
    view.rerender(list(messages, [run('aa11', 2, { running: false }), next], false))
    await settle()
    expect(cards()).toHaveLength(2)
    expect([src(0), src(1)]).toEqual([expect.stringContaining('Rk9STUVS'), expect.stringContaining('TkVYVA==')])
    view.unmount()
  })

  it('is asked for on its own, once the gateway no longer knows the run before it', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    vi.spyOn(api, 'computerUseLiveVisibility').mockImplementation(async (key, visible, _client, id) => {
      posts.push([key, visible, id])
      return id === 'aa11' ? { ok: false, code: 'unknown_run' } : { ok: true, session_key: 'subagent:aa11', visible, heartbeat_s: 10 }
    })
    const messages = [user(0), launch(1, 'aa11'), reply(2)]
    const view = renderWithProviders(list(messages, [run('aa11', 1)]))
    await settle()
    view.rerender(list(messages, [run('aa11', 1), run('ff22', 2, { session: 'subagent:aa11' })]))
    await settle()
    for (let i = 0; i < 3; i += 1) { await act(async () => { vi.advanceTimersByTime(10_000) }); await settle() }
    const asked = (id: string) => posts.filter(p => p[1] && p[2] === id).length
    expect([asked('aa11'), asked('ff22')]).toEqual([1, 4])
    view.unmount()
    vi.useRealTimers()
  })

  it('paints and answers only a stream of its own run', async () => {
    const view = renderWithProviders(list([user(0), launch(1, 'aa11'), reply(3, true)], [run('aa11', 2)], false))
    await settle()
    await paint('subagent:aa11', 'Next', 'bb22')
    expect(cards()[0].dataset.state).not.toBe('live')
    expect(cards()[0]).not.toHaveTextContent('Next')
    expect(acks).toEqual([])
    await paint('subagent:aa11', 'Sheet')
    expect(cards()[0].dataset.state).toBe('live')
    expect(acks).toEqual([[CHAT, 'st-Sheet', 1, 'aa11']])
    view.unmount()
  })

  it.each([['before', false], ['while', true]])('leaves a frame that came %s the last run\'s card listened to the card of the run it names', (_when, listens) => {
    const got: string[] = []
    const leave = computerUseLiveStore.join()
    const listen = (id: string) => computerUseLiveStore.subscribeFrames('subagent:aa11', frame => got.push(`${id} ${frame.header.seq}`), id)
    const come = (seq: number) => computerUseLiveStore.applyBinary(encodeLiveFrame({ type: 'computer_use_live_frame', session_key: 'subagent:aa11', stream: 's2', seq, w: 640, h: 400, app: 'Next', run: 'bb22' }, new Uint8Array([0xff, 0xd8, 1])))
    const off = listens ? [listen('aa11')] : []
    come(1)
    come(2)
    if (!listens) off.push(listen('aa11'))
    off.push(listen('bb22'))
    // The newest one alone, and once: a card that comes later paints no old frame.
    expect(got).toEqual(['bb22 2'])
    off.push(listen('bb22'))
    come(3)
    expect(got).toEqual(['bb22 2', 'bb22 3', 'bb22 3'])
    off.forEach(stop => stop())
    leave()
  })

  it('shows a run\'s own screenshot whatever the gateway\'s clock says', async () => {
    const view = renderWithProviders(list([user(0), launch(1, 'aa11'), reply(3, true)], [run('aa11', 2)], false))
    await settle()
    await shot('Rk9STUVS', 'aa11', T0 - 3600)
    expect(src(0)).toContain('Rk9STUVS')
    view.unmount()
  })
})

describe('a full-screen view opened on a card that has ended', () => {
  it('keeps the card\'s own picture while the work goes on further down', async () => {
    const shot = (data: string, at: number) => act(async () => { window.dispatchEvent(new CustomEvent('kirocrew-computer-use-frame', { detail: { data, format: 'jpeg', session_key: 'dashboard:chat-1', app: 'Sheet', ts: T0 + at } })) })
    const above = [user(0), tool(1, 'computer_click')]
    const view = renderWithProviders(list(above))
    await settle()
    await shot('Q0hBVA==', 1.5)
    view.rerender(list([...above, steer(2), tool(3, 'computer_click')]))
    await settle()
    const first = () => cards()[0]
    expect(first().dataset.state).toBe('ended')
    const watched = posts.length
    act(() => { within(first()).getByTestId('cu-live-expand').click() })
    await settle()
    await shot('TkVYVA==', 4)
    expect(first().dataset.state).toBe('ended')
    expect(posts).toHaveLength(watched)
    act(() => { fireEvent.keyDown(document, { key: 'Escape' }) })
    await settle()
    expect(first().querySelector('img')?.getAttribute('src')).toContain('Q0hBVA==')
    view.unmount()
  })

})

describe('two run turns whose Computer Use calls share a display turn', () => {
  const mark = (m: ChatMessage) => ({ ...m, meta: { ...m.meta, turn_end: true } })
  const queued = user(2, { queuedEntryId: 'q1' })
  const first = [user(0), tool(1, 'computer_click'), queued, tool(3, 'computer_get_state'), mark(reply(4, true))]

  it('places one card for each, and leaves one in each part of a work that a message parted', () => {
    expect(placed(first)).toEqual([])
    expect(placed([...first, tool(5, 'computer_list_apps')])).toEqual([{ at: 3, desktopFrom: 'call:tc-3 call:tc-5' }])
    expect(placed([...first, tool(5, 'computer_list_apps'), steer(6), tool(7, 'computer_click')])).toEqual([{ at: 3, desktopFrom: 'call:tc-3 call:tc-5' }])
    expect(placed([user(0), tool(1, 'computer_click'), steer(2), tool(3, 'computer_click')], { running: false })).toEqual([])
  })

  it('tells two calls apart that an engine which started over gave one id', () => {
    const again = { ...tool(5, 'computer_click'), meta: { ...tool(5, 'computer_click').meta, tool_call_id: 'tc-3' } }
    for (const rowIds of [false, true]) {
      const items = rows([...first, again].map((m, i) => (rowIds ? { ...m, meta: { ...m.meta, mid: `m${i}` } } : m)))
      const cards = placeLiveCards(items, true, []).get(items[3])?.desktopCards ?? []
      expect(cards).toHaveLength(2)
      expect(new Set(cards.flatMap(c => [c.anchor.key, c.after])).size).toBe(2)
    }
    const { container } = renderWithProviders(list([...first, again]))
    const text = container.innerHTML
    expect(text.indexOf('data-state="ended"')).toBeLessThan(text.indexOf('reply 4'))
    expect(text.indexOf('data-state="waiting"')).toBeGreaterThan(text.indexOf('reply 4'))
  })

  it('never shows the first one\'s screenshot as the second one\'s, and only the second one watches', async () => {
    const view = renderWithProviders(list(first.slice(0, 4)))
    await settle()
    await act(async () => { window.dispatchEvent(new CustomEvent('kirocrew-computer-use-frame', { detail: { data: 'Q0hBVA==', format: 'jpeg', session_key: 'dashboard:chat-1', app: 'Sheet', ts: T0 + 3.5 } })) })
    view.rerender(list([...first, tool(5, 'computer_list_apps')]))
    await settle()
    const shown = cards().slice(-2)
    expect(shown.map(c => c.dataset.state)).toEqual(['ended', 'waiting'])
    expect(shown.map(c => c.querySelector('img') !== null)).toEqual([true, false])
    view.unmount()
  })
})

describe('in a crewmate\'s chat, which draws no tool rows', () => {
  it('has a row for a run only while its card has something to show', async () => {
    const messages = [launch(1, 'aa11')]
    const row = (over: Partial<DrivingRun> = {}) => withAgentCardRows(messages, [run('aa11', 2, over)]).length - 1
    const ended = { running: false }
    expect([row(), row(ended)]).toEqual([1, 0])
    // The page held its live picture as the run ended: only the card on screen has it.
    const view = renderWithProviders(list([user(0), ...messages], [run('aa11', 2)], false))
    await settle()
    await paint('subagent:aa11', 'Sheet')
    view.rerender(list([user(0), ...messages], [run('aa11', 2, ended)], false))
    await settle()
    expect(cards()[0].dataset.state).toBe('ended')
    expect(row(ended)).toBe(1)
    // The same chat in another pane: its card held the picture too, and goes first.
    const other = renderHookWithProviders(() => useShows('subagent:aa11', 'run:aa11', true))
    other.unmount()
    expect(row(ended)).toBe(1)
    view.unmount()
    expect(row(ended)).toBe(0)
  })

  it('keeps the card of a run whose own rows are all hidden, with nothing drawn above it', () => {
    // A first patrol: the nudge and the launch are not drawn. And a prompt on an older page.
    const nudge: ChatMessage = { role: 'nudge', content: 'patrol', cls: '', ts: String(T0) }
    const drawn = (messages: ChatMessage[], runs: DrivingRun[]) =>
      filterCrewmateChatWithLiveCards(withAgentCardRows(messages, runs)).map(m => (m.role === CREWMATE_AGENT_ROLE ? (m.meta?.drivingRun as DrivingRun).id : m.content))
    expect(drawn([nudge, launch(1, 'aa11'), reply(3)], [run('aa11', 2)])).toEqual(['aa11', 'reply 3'])
    expect(drawn([tool(1, 'shell'), reply(3)], [run('aa11', 1), run('cc33', 1.5)])).toEqual(['aa11', 'cc33', 'reply 3'])
    // It stays with the row that started it, not with the last row before a late start.
    expect(drawn([user(0), launch(1, 'aa11'), reply(3), user(5)], [run('aa11', 5)])).toEqual(['ask 0', 'aa11', 'reply 3', 'ask 5'])
    // Between two calls of the chat's own, it changes neither card.
    expect(drawn([user(0), tool(1, 'computer_click'), launch(2, 'aa11'), tool(4, 'computer_click')], [run('aa11', 3)])).toEqual(['ask 0', '🔧 computer_click', 'aa11'])
  })

  it('gives the card its row\'s time, so an earlier conversation folds with its cards, and no unread marker', () => {
    const [, card] = withAgentCardRows([launch(1, 'aa11')], [run('aa11', 2)])
    expect(card.ts).toBe(String(T0 + 1))
    expect(isProvisionalRow(card)).toBe(true)
  })

  it('follows its row, and has none when that row is not here', async () => {
    const messages = [user(0), reply(1), user(10), reply(11)]
    const shown = withAgentCardRows(messages, [run('aa11', 1), run('bb22', 11), run('old', -5)])
    expect(shown.map(m => (m.role === CREWMATE_AGENT_ROLE ? (m.meta?.drivingRun as DrivingRun).id : m.content))).toEqual(['ask 0', 'reply 1', 'aa11', 'ask 10', 'reply 11', 'bb22'])
    expect(withAgentCardRows(messages, [])).toBe(messages)
    renderWithProviders(<ChatMessageList messages={shown} running renderers={crewmateLiveCardRenderers('member-ana')} />)
    await settle()
    expect(cards()).toHaveLength(2)
    expect(posts).toEqual([['member-ana', true, 'aa11'], ['member-ana', true, 'bb22']])
  })
})
