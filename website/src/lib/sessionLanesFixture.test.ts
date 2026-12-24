/**
 * The sidebar's lane rule against the fixture the desktop agent's report is checked
 * against too (test/fixtures/session_lanes.json): `inferLane` over one row and its
 * signals, and `crewLaneSets` over a whole list.
 */
import { describe, expect, it } from 'vitest'
import fixture from '../../../test/fixtures/session_lanes.json'
import { turnOffCrewModeAsLts } from '../test/crewModeOff'
import { crewLaneSets } from '../pages/chat-sidebar/board'
import { inferLane, type LaneExtras, type LaneSlotFields } from '../pages/chat/sessionLane'

// Typed over the rule's own inputs, so a field it gains fails the type check here
// until it is listed, and the test below until a case holds it.
const FIELDS: Record<keyof LaneSlotFields, true> = {
  pending_approval: true, needs_input: true, has_options: true, interrupted: true, running: true,
  admission_queued: true, subagents_running: true, subagents_running_routed: true, queue_depth: true,
  queue_held_depth: true,
}
const SIGNALS: Record<keyof LaneExtras, true> = {
  subagentAwaiting: true, workflowActive: true, goalLoopActive: true, detailedSubagentsRunning: true,
  crewBusy: true, crewOpenWork: true, crewStalled: true, crewPerson: true, crewApproval: true,
}

interface RuleCase { name: string; row: LaneSlotFields; signals: LaneExtras; lane: string }
interface CrewCase {
  name: string; lts: boolean; now: number
  rows: Parameters<typeof crewLaneSets>[0]; expected: Record<string, string[]>
}
const { rule, crews } = fixture as unknown as { rule: RuleCase[]; crews: CrewCase[] }

describe('the shared session lanes fixture', () => {
  for (const c of rule) it(c.name, () => { expect(inferLane(c.row, c.signals)).toBe(c.lane) })

  for (const c of crews) {
    it(c.name, () => {
      if (c.lts) turnOffCrewModeAsLts()
      const sets = crewLaneSets(c.rows, c.now)
      const named = [
        ['crewBusy', sets.busy], ['crewOpenWork', sets.open], ['crewStalled', sets.stalled],
        ['crewPerson', sets.person], ['crewApproval', sets.approval],
      ] as const
      for (const row of c.rows) {
        expect(named.filter(([, keys]) => keys.has(row.key)).map(([name]) => name)).toEqual(c.expected[row.key])
      }
    })
  }

  it('holds a case for every field and signal the rule reads', () => {
    expect(Object.keys(FIELDS).filter(f => !rule.some(c => f in c.row))).toEqual([])
    expect(Object.keys(SIGNALS).filter(f => !rule.some(c => f in c.signals))).toEqual([])
  })
})
