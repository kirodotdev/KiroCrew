import { describe, it, expect } from 'vitest'
import { SESSION_LANES, hasLiveSessionWork, hasRunningWork, inferLane, showsSubagentWork, type LaneSlotFields } from '../pages/chat/sessionLane'
import { readIndexCss } from './indexCssSource'

/** The two properties the board depends on, asserted directly rather than
 *  inferred from the rule list: a card that matches no lane vanishes, and a card
 *  that matches two is rendered twice and double-counted. */
describe('inferLane exhaustiveness and exclusivity', () => {
  const FIELDS: (keyof LaneSlotFields)[] = [
    'pending_approval', 'needs_input', 'has_options', 'interrupted',
    'running', 'subagents_running',
  ]

  it('assigns every combination of state flags to exactly one known lane', () => {
    const keys = SESSION_LANES.map(l => l.key)
    // 2^6 flag combinations × sub-agent-approval present/absent.
    for (let mask = 0; mask < 1 << FIELDS.length; mask++) {
      for (const subagentAwaiting of [0, 2]) {
        const slot: LaneSlotFields = {}
        FIELDS.forEach((f, i) => {
          if (!(mask & (1 << i))) return
          slot[f as Exclude<keyof LaneSlotFields, 'queue_depth' | 'queue_held_depth'>] = true
        })
        const lane = inferLane(slot, { subagentAwaiting })
        expect(keys, `mask ${mask}`).toContain(lane)
        expect(keys.filter(k => k === lane)).toHaveLength(1)
      }
    }
  })

  it('files a session with no state at all under idle, never nowhere', () => {
    expect(inferLane({})).toBe('idle')
  })
})

describe('inferLane precedence', () => {
  it('ranks an owed approval above a running turn', () => {
    // A blocking approval leaves `running` true. Ranking working first would
    // render the row as a spinner and bury the decision the board exists for.
    expect(inferLane({ pending_approval: true, running: true })).toBe('needs_approval')
  })

  it('ranks a sub-agent approval above the parent looking idle', () => {
    // The parent is not running anything, so without the extras it would sort
    // to idle — the least urgent lane — while a click is owed.
    expect(inferLane({}, { subagentAwaiting: 1 })).toBe('needs_approval')
  })

  it('ignores a zero sub-agent approval count', () => {
    expect(inferLane({ running: true }, { subagentAwaiting: 0 })).toBe('working')
  })

  it('ranks an unanswered question above a running turn', () => {
    expect(inferLane({ needs_input: true, running: true })).toBe('waiting')
  })

  it('treats an options card as waiting on the user', () => {
    expect(inferLane({ has_options: true })).toBe('waiting')
  })

  it('files a session whose own turn runs under working, though its last reply offered options', () => {
    // A sub-agent result, an inject or a wake starts a turn with no user row, so the
    // row keeps the last reply's options while that turn runs.
    expect(inferLane({ has_options: true, running: true })).toBe('working')
    // A turn still waiting in fair admission is in flight, as without the options.
    expect(inferLane({ has_options: true, running: true, admission_queued: true })).toBe('working')
    // Once that turn ends or is cancelled, the options still wait on the person.
    expect(inferLane({ has_options: true, running: false })).toBe('waiting')
    expect(inferLane({ has_options: true, interrupted: true })).toBe('waiting')
    // An owed approval or question still outranks the running turn.
    expect(inferLane({ has_options: true, running: true, needs_input: true })).toBe('waiting')
    expect(inferLane({ has_options: true, running: true, pending_approval: true })).toBe('needs_approval')
  })

  it('files a conductor whose crew still moves under working, despite its options line', () => {
    expect(inferLane({ has_options: true }, { crewBusy: true })).toBe('working')
    expect(inferLane({}, { crewBusy: true })).toBe('working')
  })

  it('files a conductor whose ledger work is still moving under idle, despite its options line', () => {
    expect(inferLane({ has_options: true }, { crewOpenWork: true })).toBe('idle')
    // Its armed patrol does not make that crew read as working either.
    expect(inferLane({ has_options: true }, { crewOpenWork: true, goalLoopActive: true })).toBe('idle')
  })

  it('keeps a conductor whose own turn runs under working, even with quiet ledger work', () => {
    expect(inferLane({ running: true }, { crewStalled: true })).toBe('working')
    expect(inferLane({}, { crewStalled: true })).toBe('waiting')
  })

  it('files a conductor whose ledger names the person under waiting, even with its crew moving', () => {
    expect(inferLane({}, { crewPerson: true, crewBusy: true })).toBe('waiting')
  })

  it('keeps a conductor whose own turn runs under working, even with a ledger item on the person', () => {
    expect(inferLane({ running: true }, { crewPerson: true })).toBe('working')
    // A turn waiting in fair admission is in flight: the row reads no ledger counts
    // while `running` is set, so the ask does not file the conductor under Waiting.
    expect(inferLane({ running: true, admission_queued: true }, { crewPerson: true })).toBe('working')
    // Nor does its courtesy options line, with no crew work moving.
    expect(inferLane({ running: true, has_options: true }, { crewPerson: true })).toBe('working')
    // An explicit question card still outranks the running turn.
    expect(inferLane({ running: true, needs_input: true }, { crewPerson: true })).toBe('waiting')
  })

  it('treats an interrupted turn as waiting, not idle', () => {
    // The session sits dead until the user resumes it; idle would imply nothing
    // is owed.
    expect(inferLane({ interrupted: true })).toBe('waiting')
  })

  it('ranks live snapshot subagents above stale interruption', () => {
    // Reconnect can hydrate the slot summary before detailed child activity.
    // The board must agree with the sidebar that live work supersedes the old turn.
    expect(inferLane({ interrupted: true, subagents_running: true })).toBe('working')
  })

  it('ranks an approval above a question', () => {
    expect(inferLane({ pending_approval: true, needs_input: true })).toBe('needs_approval')
  })
})

describe('inferLane working signals', () => {
  it('counts a plain running turn', () => {
    expect(inferLane({ running: true })).toBe('working')
  })

  it('ignores a legacy orchestrating flag on the payload', () => {
    const legacy: LaneSlotFields & { orchestrating?: boolean } = { orchestrating: true }
    expect(inferLane(legacy)).toBe('idle')
  })

  it('counts sub-agents running under an idle parent', () => {
    expect(inferLane({ subagents_running: true })).toBe('working')
  })

  it('counts a cron run\'s or a nested child the panel draws here', () => {
    // The gateway's `subagents_running` stays the exact-key answer Resume all
    // counts by; the routed field is what the row shows.
    expect(inferLane({ subagents_running: false, subagents_running_routed: true })).toBe('working')
    expect(hasRunningWork({ subagents_running_routed: true })).toBe(true)
    // An older gateway sends no routed field: its exact-key answer still shows.
    expect(showsSubagentWork({ subagents_running: true })).toBe(true)
    expect(showsSubagentWork({ subagents_running: false, subagents_running_routed: false })).toBe(false)
  })

  it('keeps an interrupted row in Waiting while only routed children run', () => {
    // Resume all offers that row (it counts by `subagents_running`), so the lane
    // must not file it under Working, and nothing the server gates on reads it.
    expect(inferLane({ interrupted: true, subagents_running_routed: true })).toBe('waiting')
    expect(hasLiveSessionWork({ interrupted: true, subagents_running_routed: true })).toBe(false)
    expect(hasRunningWork({ interrupted: true, subagents_running_routed: true })).toBe(false)
    expect(inferLane({ interrupted: true, subagents_running: true, subagents_running_routed: true })).toBe('working')
  })

  it('counts a queued prompt behind a finished turn', () => {
    expect(inferLane({ queue_depth: 1 })).toBe('working')
  })

  it('counts an armed monitor loop between cycles', () => {
    // The loop wakes the session on its own, so it is working rather than idle
    // even in the gap where no turn is in flight.
    expect(inferLane({}, { goalLoopActive: true })).toBe('working')
  })

  it('keeps an interrupted armed loop waiting until live work resumes', () => {
    expect(inferLane({ interrupted: true }, { goalLoopActive: true })).toBe('waiting')
  })

  it('counts a dynamic workflow running against an otherwise-idle slot', () => {
    // A workflow is tracked in the store, not on the slot payload, so `running`
    // is false while it executes. Without it the board files the session as Idle
    // while its own row renders a workflow spinner.
    expect(inferLane({ running: false }, { workflowActive: true })).toBe('working')
  })

  it.each([
    ['queued work', { queue_depth: 1 }, {}],
    ['dynamic workflow', {}, { workflowActive: true }],
    ['detailed subagents', {}, { detailedSubagentsRunning: true }],
  ])('ranks %s above stale interruption', (_name, slot, extras) => {
    expect(inferLane({ interrupted: true, ...slot }, extras)).toBe('working')
  })

  it('does not treat absent live work as work', () => {
    expect(inferLane({}, { workflowActive: false, goalLoopActive: false })).toBe('idle')
  })

  it('does not treat a zero queue depth as work', () => {
    expect(inferLane({ queue_depth: 0 })).toBe('idle')
  })

  it('does not treat restored cards as work: nothing sends them on their own', () => {
    expect(inferLane({ queue_depth: 2, queue_held_depth: 2 })).toBe('idle')
    expect(inferLane({ interrupted: true, queue_depth: 1, queue_held_depth: 1 })).toBe('waiting')
    expect(inferLane({ queue_depth: 2, queue_held_depth: 1 })).toBe('working')
  })
})

describe('SESSION_LANES', () => {
  it('orders the lanes most-urgent first', () => {
    expect(SESSION_LANES.map(l => l.key)).toEqual(['needs_approval', 'waiting', 'working', 'idle'])
  })

  it('ends on idle so the fallback lane is the rightmost column', () => {
    expect(SESSION_LANES[SESSION_LANES.length - 1].key).toBe('idle')
  })

  it('gives every lane a distinct key and a label key', () => {
    const keys = SESSION_LANES.map(l => l.key)
    expect(new Set(keys).size).toBe(keys.length)
    for (const lane of SESSION_LANES) {
      expect(lane.labelKey).toMatch(/^pages\.chatSidebar\.lane_/)
      expect(lane.color).toMatch(/^var\(--/)
    }
  })

  it('names only CSS custom properties the theme actually defines', () => {
    // A `var(--x)` that no theme block defines resolves to nothing: the lane's
    // accent dot renders transparent and its label silently inherits. That is
    // invisible to a type-check and to every behavioural test, and it shipped
    // once -- the idle lane used `--text-muted`, which is defined nowhere.
    const css = readIndexCss()
    const defined = new Set(
      [...css.matchAll(/(--[a-z0-9-]+)\s*:/gi)].map(m => m[1].toLowerCase()),
    )
    expect(defined.size).toBeGreaterThan(20) // guard against a bad read
    for (const lane of SESSION_LANES) {
      const token = /^var\((--[a-z0-9-]+)\)$/i.exec(lane.color)?.[1]?.toLowerCase()
      expect(token, `${lane.key} colour is not a plain var() token: ${lane.color}`).toBeTruthy()
      expect(defined, `${lane.key} uses undefined token ${token}`).toContain(token)
    }
  })
})
