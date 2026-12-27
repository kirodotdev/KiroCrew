import { describe, expect, it } from 'vitest'
import { crewLaneSets, laneExtrasFor } from '../pages/chat-sidebar/board'
import { inferLane } from '../pages/chat/sessionLane'

const NOW = 1_800_000_000_000
const signals = (sets: ReturnType<typeof crewLaneSets>) => ({
  subagentStartedCounts: {}, subagentApprovalCounts: {}, workflowActiveSet: new Set<string>(), automationRunningSet: new Set<string>(),
  crewBusySet: sets.busy, crewOpenSet: sets.open, crewStalledSet: sets.stalled, crewPersonSet: sets.person, crewApprovalSet: sets.approval,
})

describe('crewLaneSets — the board lane of a conductor', () => {
  it('a conductor with an [OPTIONS:] line and a worker mid-turn files under Working', () => {
    const slots = [
      { key: 'k', running: false, has_options: true },
      { key: 'w', running: true, created_by: 'k' },
    ]
    const sets = crewLaneSets(slots, NOW)
    expect(inferLane(slots[0], laneExtrasFor('k', signals(sets)))).toBe('working')
  })

  it('a parked worker\'s open item files its conductor under Idle, not Waiting on you', () => {
    const slots = [
      { key: 'k', running: false, has_options: true,
        crew_work: { open: 1, person: 0, items: [{ worker: 'w', stale_at_ms: NOW + 60_000 }] } },
      { key: 'w', running: false, created_by: 'k' },
    ]
    expect(inferLane(slots[0], laneExtrasFor('k', signals(crewLaneSets(slots, NOW))))).toBe('idle')
  })

  it('an item on a person files the conductor under Waiting on you', () => {
    const slots = [{ key: 'k', running: false, crew_work: { open: 1, person: 1, items: [] } }]
    expect(inferLane(slots[0], laneExtrasFor('k', signals(crewLaneSets(slots, NOW))))).toBe('waiting')
  })

  it('a crew worker waiting on a tool approval files its busy conductor under Needs approval', () => {
    const slots = [
      { key: 'k', running: false, has_options: true },
      { key: 'w', running: true, pending_approval: true, created_by: 'k' },
    ]
    expect(inferLane(slots[0], laneExtrasFor('k', signals(crewLaneSets(slots, NOW))))).toBe('needs_approval')
  })

  it('a conductor whose ledger work went quiet files under Waiting on you, like its Stalled row', () => {
    const slots = [
      { key: 'k', running: false, has_options: true,
        crew_work: { open: 1, person: 0, items: [{ worker: 'w', stale_at_ms: NOW - 1 }] } },
      { key: 'w', running: false, created_by: 'k' },
    ]
    expect(inferLane(slots[0], laneExtrasFor('k', signals(crewLaneSets(slots, NOW))))).toBe('waiting')
  })

  it("a worker whose sub-agent batch runs between its turns keeps its conductor in Working", () => {
    const slots = [
      { key: 'k', running: false,
        crew_work: { open: 1, person: 0, items: [{ worker: 'w', stale_at_ms: NOW + 60_000 }] } },
      { key: 'w', running: false, subagents_running: true, created_by: 'k' },
    ]
    expect(inferLane(slots[0], laneExtrasFor('k', signals(crewLaneSets(slots, NOW))))).toBe('working')
    const done = [slots[0], { ...slots[1], subagents_running: false }]
    expect(inferLane(done[0], laneExtrasFor('k', signals(crewLaneSets(done, NOW))))).toBe('idle')
  })

  it("a worker whose turn waits in admission keeps its conductor busy, as its own card is Working", () => {
    const slots = [
      { key: 'k', running: false, has_options: true },
      { key: 'w', running: true, admission_queued: true, created_by: 'k' },
    ]
    expect(crewLaneSets(slots, NOW).busy.has('k')).toBe(true)
  })

  it('a conductor whose only running work is a remote worker files under Working, and Idle once that answer ages out', () => {
    const slots = [
      { key: 'k', running: false, has_options: true,
        crew_work: { open: 1, person: 0, items: [{ worker: '', stale_at_ms: 0, remote_running_until_ms: NOW + 60_000 }] } },
    ]
    expect(inferLane(slots[0], laneExtrasFor('k', signals(crewLaneSets(slots, NOW))))).toBe('working')
    expect(inferLane(slots[0], laneExtrasFor('k', signals(crewLaneSets(slots, NOW + 60_000))))).toBe('idle')
  })

  it('a remote worker running beside a stalled local item files under Waiting on you, like its Stalled row', () => {
    const slots = [
      { key: 'k', running: false, has_options: true,
        crew_work: { open: 2, person: 0, items: [{ worker: '', stale_at_ms: 0, remote_running_until_ms: NOW + 60_000 }, { worker: 'w', stale_at_ms: NOW - 1 }] } },
      { key: 'w', running: false, created_by: 'k' },
    ]
    expect(inferLane(slots[0], laneExtrasFor('k', signals(crewLaneSets(slots, NOW))))).toBe('waiting')
  })

  it('with no crew at all, an [OPTIONS:] line still files under Waiting on you', () => {
    const slots = [{ key: 'k', running: false, has_options: true }]
    expect(inferLane(slots[0], laneExtrasFor('k', signals(crewLaneSets(slots, NOW))))).toBe('waiting')
  })
})
