import { describe, expect, it } from 'vitest'
import type { ChatMessage } from '../../../types'
import type { BackgroundTask } from '../../../api/client/backgroundTasks'
import { parseBackgroundTask } from './backgroundTasksData'
import { pendingWakeApproval, promptBeforeTool, turnIsWake, wakeTurnStartingAt } from './wakeTurns'
import { liveWakeStart } from './wakeRows'
import { opensRunTurn } from '../groupDisplayItems'

const row = (role: string, over: Partial<ChatMessage> = {}): ChatMessage => ({ role, content: '', cls: '', ...over })
const agent = (meta: Record<string, unknown> = {}) => row('assistant', { content: 'Tests failed', meta: { origin: { kind: 'agent', reason: 'job_end', task_id: 't1' }, ...meta } })

function task(over: Record<string, unknown>): BackgroundTask {
  return parseBackgroundTask({
    id: 't1', slot: 's', backend: 'kas', kind: 'shell', description: 'pytest', status: 'failed', stop_reason: null,
    started_at: '2026-12-16T10:00:00Z', ended_at: '2026-12-16T10:05:00Z', duration_ms: 300000, exit_code: null,
    tool_call_id: 'call-1', can_cancel: false, can_read_output: true, updated_at: '', ...over,
  })!
}

describe('wakeTurnStartingAt', () => {
  it('puts the divider on the first row of the agent-started turn', () => {
    const msgs = [row('user', { content: 'run the tests' }), row('assistant', { meta: { turn_stats: { credits: 1 } } }), row('tool', { meta: { tool_call_id: 'x' } }), agent()]
    expect(wakeTurnStartingAt(msgs, 1)).toBeNull()
    expect(wakeTurnStartingAt(msgs, 2)).toMatchObject({ reason: 'job_end', taskId: 't1' })
    expect(wakeTurnStartingAt(msgs, 3)).toBeNull()
  })

  it('leaves a prompt\'s own tool and stop rows in its turn when it wrote no reply', () => {
    const msgs = [row('user'), row('tool', { meta: { tool_call_id: 'x' } }), row('system', { cls: 'stop_event' }), agent()]
    expect(wakeTurnStartingAt(msgs, 1)).toBeNull()
    expect(wakeTurnStartingAt(msgs, 2)).toBeNull()
    expect(wakeTurnStartingAt(msgs, 3)).toMatchObject({ reason: 'job_end' })
  })

  it('leaves a stopped turn\'s rows after its last reply in that turn, up to its stop card', () => {
    const stats = { turn_stats: { credits: 0.1 } }
    const msgs = [row('user'), row('assistant', { meta: stats }), row('tool'), row('system', { meta: { kind: 'stop_event' } }), row('tool'), agent()]
    expect(wakeTurnStartingAt(msgs, 2)).toBeNull()
    expect(wakeTurnStartingAt(msgs, 3)).toBeNull()
    expect(wakeTurnStartingAt(msgs, 4)).toMatchObject({ reason: 'job_end' })
    const failed = [row('user'), row('assistant', { meta: stats }), row('tool'), row('error'), agent()]
    expect(wakeTurnStartingAt(failed, 2)).toBeNull()
    expect(wakeTurnStartingAt(failed, 4)).toMatchObject({ reason: 'job_end' })
  })

  it('leaves the tool rows of a reply that did not finish its turn in that turn', () => {
    const msgs = [row('user'), row('assistant'), row('tool'), agent()]
    expect(wakeTurnStartingAt(msgs, 2)).toBeNull()
    expect(wakeTurnStartingAt(msgs, 3)).toMatchObject({ reason: 'job_end' })
  })

  it('draws one divider when the window opens on the turn\'s tool rows', () => {
    const msgs = [row('tool'), row('tool'), agent()]
    expect(wakeTurnStartingAt(msgs, 0)).toMatchObject({ reason: 'job_end' })
    expect(wakeTurnStartingAt(msgs, 1)).toBeNull()
    expect(wakeTurnStartingAt(msgs, 2)).toBeNull()
  })

  it('marks a wake turn with no tool rows on its reply', () => {
    const msgs = [row('user'), row('assistant'), agent({ turn_stats: { credits: 0.26 } })]
    expect(wakeTurnStartingAt(msgs, 2)).toMatchObject({ reason: 'job_end', credits: 0.26 })
  })

  it('marks nothing for an agent-started turn that names no background-task reason', () => {
    const msgs = [row('user'), row('assistant'), row('assistant', { meta: { origin: { kind: 'agent' } } })]
    expect(wakeTurnStartingAt(msgs, 2)).toBeNull()
  })

  it('marks nothing in a turn a person started', () => {
    const msgs = [row('user'), row('tool'), row('assistant')]
    expect(wakeTurnStartingAt(msgs, 1)).toBeNull()
  })

  it('draws one divider for a turn whose reply is split around a tool call, with the last segment\'s credits', () => {
    const origin = { origin: { kind: 'agent', reason: 'job_end', task_id: 't1' } }
    const msgs = [
      row('user'), row('assistant', { meta: { turn_stats: { credits: 1 } } }),
      row('assistant', { meta: origin }), row('tool'),
      row('assistant', { meta: { ...origin, turn_stats: { credits: 0.31 } } }),
    ]
    expect(wakeTurnStartingAt(msgs, 2)).toMatchObject({ reason: 'job_end', credits: 0.31 })
    expect(wakeTurnStartingAt(msgs, 3)).toBeNull()
    expect(wakeTurnStartingAt(msgs, 4)).toBeNull()
  })

  it('starts a second divider when the next agent turn is for another task or the first one ended', () => {
    const a = { origin: { kind: 'agent', reason: 'job_end', task_id: 't1' }, turn_stats: { credits: 0.2 } }
    const b = { origin: { kind: 'agent', reason: 'job_end', task_id: 't2' } }
    const msgs = [row('user'), row('assistant'), row('assistant', { meta: a }), row('assistant', { meta: b })]
    expect(wakeTurnStartingAt(msgs, 2)).toMatchObject({ taskId: 't1' })
    expect(wakeTurnStartingAt(msgs, 3)).toMatchObject({ taskId: 't2' })
  })
})

describe('pendingWakeApproval', () => {
  const wakeReply = row('assistant', { meta: { origin: { kind: 'agent', reason: 'job_end', task_id: 't1' } } })

  it('links the task the waiting turn names to the card', () => {
    const msgs = [row('user'), row('assistant'), wakeReply, row('permission', { meta: { tool_call_id: 'call-9' } })]
    expect(pendingWakeApproval(msgs, [task({})])).toEqual({ taskId: 't1', toolCallId: 'call-9' })
  })

  it('never takes a person\'s own turn for one, even when a task ended during it', () => {
    const msgs = [row('user', { ts: '2026-12-16T09:00:00Z' }), row('assistant'), row('permission', { meta: { tool_call_id: 'c' } })]
    expect(pendingWakeApproval(msgs, [task({})])).toBeNull()
  })

  it('puts a check-in\'s ask on no ended task, since its own job still runs', () => {
    const checkIn = row('assistant', { meta: { origin: { kind: 'agent', reason: 'check_in', task_id: null } } })
    const msgs = [row('user'), row('assistant'), checkIn, row('permission', { meta: { tool_call_id: 'c' } })]
    expect(pendingWakeApproval(msgs, [task({})])).toBeNull()
  })

  it('links nothing when the card is answered', () => {
    const msgs = [row('user'), wakeReply, row('permission', { meta: { tool_call_id: 'c', resolved: 'approved' } })]
    expect(pendingWakeApproval(msgs, [task({})])).toBeNull()
  })
})

describe('system notices inside an agent-started turn', () => {
  const notice = row('assistant', { content: 'Context compacted', meta: { kind: 'compaction' } })
  it('still read the turn as a wake turn after a compaction notice', () => {
    expect(turnIsWake([row('user'), row('assistant', { meta: { turn_stats: {} } }), agent(), notice])).toBe(true)
  })
  it('draw one divider and keep the last segment\'s credits across a notice', () => {
    const msgs = [row('user'), row('assistant', { meta: { turn_stats: {} } }), agent(), notice, agent({ turn_stats: { credits: 0.4 } })]
    expect(wakeTurnStartingAt(msgs, 2)).toMatchObject({ credits: 0.4 })
    expect(wakeTurnStartingAt(msgs, 3)).toBeNull()
    expect(wakeTurnStartingAt(msgs, 4)).toBeNull()
  })
})

describe('a wake turn announced before its first reply', () => {
  const origin = { reason: 'job_end' as const, taskId: 't1', credits: null }
  // The announcement came after the first two rows.
  const live = { origin, afterTs: 'r2' }
  it('counts once background_wake_turn names it, for the rows after it', () => {
    const msgs = [row('user', { ts: 'r1' }), row('assistant', { ts: 'r2', meta: { turn_stats: {} } }), row('tool', { ts: 'r3' })]
    expect(turnIsWake(msgs)).toBe(false)
    expect(turnIsWake(msgs, live)).toBe(true)
  })
  it('counts before the previous reply has its footer', () => {
    // The person's turn ended and its stats are not stamped yet.
    const msgs = [row('user', { ts: 'r1' }), row('assistant', { ts: 'r2' }), row('tool', { ts: 'r3' })]
    expect(turnIsWake(msgs, live)).toBe(true)
  })
  it('finds its point again after a reload changed the rows before it', () => {
    const msgs = [row('assistant', { ts: 'r0' }), row('user', { ts: 'r1' }), row('assistant', { ts: 'r2' }), row('tool', { ts: 'r3' })]
    expect(turnIsWake(msgs, live)).toBe(true)
  })
  it('counts when it came before the chat\'s history loaded', () => {
    // Announced with no rows held; the history then lands with the prompt, its
    // reply (no footer yet) and the wake turn's tool row.
    const cold = { origin, afterTs: null }
    const msgs = [row('user', { ts: 'r1' }), row('assistant', { ts: 'r2' }), row('tool', { ts: 'r3' })]
    expect(turnIsWake(msgs, cold)).toBe(true)
    expect(turnIsWake([row('user', { ts: 'r1' }), row('tool', { ts: 'r2' })], cold)).toBe(false)
  })
  it('stops counting once a reply after it ended a turn', () => {
    // A send parked during the wake turn drained into the next turn with no
    // `chat_done`: the wake turn's last reply ended it, the person's turn runs.
    const msgs = [
      row('user', { ts: 'r1' }), row('assistant', { ts: 'r2', meta: { turn_stats: {} } }), row('tool', { ts: 'r3' }),
      row('user', { ts: 'r4', meta: { queuedEntryId: 'q1' } }),
      row('assistant', { ts: 'r5', meta: { origin: { kind: 'agent', reason: 'job_end', task_id: 't1' }, turn_stats: {} } }),
      row('tool', { ts: 'r6' }),
    ]
    expect(turnIsWake(msgs, live)).toBe(false)
  })
  it('stops counting once it ended, when it came before the history loaded and a parked send took over', () => {
    // Announced with no rows; the wake turn then replied and ended, and a send
    // parked behind it drained into the next turn with no `chat_done`.
    const cold = { origin, afterTs: null }
    const msgs = [
      row('user', { ts: 'r1' }), row('assistant', { ts: 'r2', meta: { turn_stats: {} } }),
      row('tool', { ts: 'r3' }),
      row('assistant', { ts: 'r4', meta: { origin: { kind: 'agent', reason: 'job_end', task_id: 't1' }, turn_stats: {} } }),
      row('user', { ts: 'r5', meta: { queuedEntryId: 'q1' } }),
      row('tool', { ts: 'r6' }),
      row('assistant', { ts: 'r7' }),
    ]
    expect(liveWakeStart(msgs, cold, opensRunTurn)).toBe(-1)
    expect(turnIsWake(msgs, cold)).toBe(false)
  })
  it('counts the task\'s end turn announced before the history loaded, after an earlier check-in for it', () => {
    const cold = { origin, afterTs: null }
    const msgs = [
      row('user', { ts: 'r1' }), row('assistant', { ts: 'r2', meta: { turn_stats: {} } }),
      row('assistant', { ts: 'r3', meta: { origin: { kind: 'agent', reason: 'check_in', task_id: 't1' }, turn_stats: {} } }),
      row('tool', { ts: 'r4' }),
    ]
    expect(turnIsWake(msgs, cold)).toBe(true)
  })
  it('keeps counting when a steer joins it, also before the chat\'s history loaded', () => {
    const cold = { origin, afterTs: null }
    const msgs = [row('user', { ts: 'r1' }), row('assistant', { ts: 'r2' }), row('tool', { ts: 'r3' }), row('user', { ts: 'r4', meta: { steer: true } })]
    expect(turnIsWake(msgs, cold)).toBe(true)
    expect(turnIsWake(msgs, live)).toBe(true)
  })
  it('never claims a turn a prompt opened after it', () => {
    const msgs = [row('user', { ts: 'r1' }), row('assistant', { ts: 'r2' }), row('user', { ts: 'r3' }), row('tool', { ts: 'r4' })]
    expect(turnIsWake(msgs, live)).toBe(false)
  })
})

describe('turnIsWake', () => {
  it('is a wake turn only when the newest reply segment says the agent started it', () => {
    expect(turnIsWake([row('user'), row('assistant'), row('assistant', { meta: { origin: { kind: 'agent', reason: 'job_end' } } })])).toBe(true)
    expect(turnIsWake([row('user'), row('assistant')])).toBe(false)
    expect(turnIsWake([row('user')])).toBe(false)
  })

  it('is not a wake turn once another row opened the turn now running, or the wake turn ended', () => {
    const wake = row('assistant', { meta: { origin: { kind: 'agent', reason: 'job_end' } } })
    expect(turnIsWake([row('user'), wake, row('nudge', { content: 'cycle' })])).toBe(false)
    expect(turnIsWake([row('user'), wake, row('subagent', { content: 'done' }), row('tool')])).toBe(false)
    expect(turnIsWake([row('user'), row('assistant', { meta: { origin: { kind: 'agent', reason: 'job_end' }, turn_stats: { credits: 0.2 } } })])).toBe(false)
  })
})

describe('promptBeforeTool', () => {
  it('names the prompt whose turn ran the tool row', () => {
    const msgs = [row('user', { content: 'Run the backend tests\nin the background' }), row('tool', { meta: { tool_call_id: 'call-1' } })]
    expect(promptBeforeTool(msgs, 'call-1')).toBe('Run the backend tests in the background')
    expect(promptBeforeTool(msgs, 'missing')).toBeNull()
  })

  it('names the running turn\'s prompt, not a send parked while it runs, until that send\'s turn starts', () => {
    const msgs = [
      row('user', { content: 'Run the test suite' }),
      row('user', { content: 'What is the project version?', meta: { queuedEntryId: 'q1' } }),
      row('tool', { meta: { tool_call_id: 'call-1' } }),
      row('assistant', { content: 'Started.', meta: { turn_stats: { credits: 0.1 } } }),
      row('tool', { meta: { tool_call_id: 'call-2' } }),
    ]
    expect(promptBeforeTool(msgs, 'call-1')).toBe('Run the test suite')
    expect(promptBeforeTool(msgs, 'call-2')).toBe('What is the project version?')
  })

  it('names no prompt for a tool the agent ran in a turn it started itself', () => {
    const msgs = [row('user', { content: 'hi' }), row('assistant', { meta: { turn_stats: { credits: 0.1 } } }), row('tool', { meta: { tool_call_id: 'call-1' } })]
    expect(promptBeforeTool(msgs, 'call-1')).toBeNull()
  })
})
