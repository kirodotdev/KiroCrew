import { describe, expect, it } from 'vitest'
import { CREW_GROUP_LABEL_KEY, CREW_GROUP_ORDER, CREW_GROUP_TONE, crewSubDispatcher, crewWorkerGroup, crewWorkerGroupOfRow, groupCrewWorkers, orderUnderDispatcher, summarizeCrewWorkers , liveCrewWorkers, liveMateWorkers, liveWakeWorkers, isWakeOf, mergeCrewWorkers, crewRowCounts } from './crewWorkers'
import type { CrewWorker } from '../types'

describe('crewWorkers', () => {
  it('a live row alone never says done: replying is not finishing', () => {
    expect(crewWorkerGroupOfRow({ pending_approval: true, running: true })).toBe('approval')
    // A worker's question is its conductor's (edge review R1 S2, owner decision A).
    expect(crewWorkerGroupOfRow({ needs_input: true })).toBe('with_conductor')
    expect(crewWorkerGroupOfRow({ running: true })).toBe('working')
    expect(crewWorkerGroupOfRow({ subagents_running: true })).toBe('working')
    expect(crewWorkerGroupOfRow({ messages: 3 })).toBe('waiting')
    expect(crewWorkerGroupOfRow({ messages: 0 })).toBe('waiting')
  })

  it('takes the group the API row carries', () => {
    const w = (over: Partial<CrewWorker>) => ({ key: 'k', title: '', agent: '', status: 'idle', group: 'waiting', last_activity: '', ledger_item: '', created_by: '', ...over }) as CrewWorker
    expect(crewWorkerGroup(w({ group: 'done', status: 'idle' }))).toBe('done')
    expect(groupCrewWorkers([w({ key: 'a', group: 'done' }), w({ key: 'b', group: 'approval' }), w({ key: 'c', group: 'with_conductor' })]).map(g => g.group))
      .toEqual(['approval', 'with_conductor', 'done'])
    expect(groupCrewWorkers([w({ key: 'a', group: 'waiting' }), w({ key: 'b', group: 'interrupted' })]).map(g => g.group))
      .toEqual(['interrupted', 'waiting'])
  })

  it('has no group that says a worker needs the person', () => {
    expect(CREW_GROUP_ORDER).not.toContain('needs_you')
  })

  // The server's table (test_crew_mode_workers.py: status, messages -> group), restated
  // as live-row flags, so the client mirror cannot drift from it.
  it.each([
    [{ pending_approval: true, messages: 4 }, 'approval'],
    [{ needs_input: true, messages: 4 }, 'with_conductor'],
    [{ running: true, messages: 0 }, 'working'],
    [{ subagents_running: true, messages: 0 }, 'working'],
    // An open question blocks the turn: the server reads it before `running`.
    [{ running: true, needs_input: true, messages: 4 }, 'with_conductor'],
    // The server says done only from a closed tab or the ledger; a row has neither.
    [{ messages: 2 }, 'waiting'],
    [{ messages: 0 }, 'waiting'],
    // The last turn got no reply (an error, or nothing, after its opener).
    [{ interrupted: true, messages: 2 }, 'interrupted'],
    [{ interrupted: false, messages: 2 }, 'waiting'],
    // A new turn running, a question or an approval outranks it, as on the server.
    [{ interrupted: true, running: true, messages: 2 }, 'working'],
    [{ interrupted: true, subagents_running: true, messages: 2 }, 'working'],
    [{ interrupted: true, needs_input: true, messages: 2 }, 'with_conductor'],
    [{ interrupted: true, pending_approval: true, messages: 2 }, 'approval'],
  ] as const)('a live row %o groups as %s', (row, group) => {
    expect(crewWorkerGroupOfRow(row)).toBe(group)
  })

  describe('live rows: the open workers the slot store names on its own', () => {
    const slots = [
      { key: 'root', title: 'Root', crew_mode_root: true },
      { key: 'w-run', title: 'Runner', agent: 'kirocrew-worker', crew_root: 'root', running: true, created_by: 'root', last_turn_ts: '2026-10-28T10:00:00Z' },
      { key: 'w-ask', title: '', crew_root: 'root', pending_approval: true, created_by: 'root' },
      { key: 'w-sub', title: 'Grandchild', crew_root: 'root', created_by: 'w-run' },
      { key: 'other', title: 'Another root\'s worker', crew_root: 'elsewhere' },
      { key: 'peer', title: 'A peer\'s worker', crew_root: 'root', peer_id: 'inst-a' },
    ]
    it('shapes a root\'s own open workers as list rows: state to status and group, lineage kept', () => {
      const rows = liveCrewWorkers(slots, 'root')
      expect(rows.map(r => r.key)).toEqual(['w-run', 'w-ask', 'w-sub'])
      expect(rows[0]).toMatchObject({ status: 'working', group: 'working', agent: 'kirocrew-worker', last_activity: '2026-10-28T10:00:00Z', created_by: 'root', ledger_item: '' })
      expect(rows[1]).toMatchObject({ status: 'needs_approval', group: 'approval', title: '' })
      expect(rows[2]).toMatchObject({ status: 'idle', group: 'waiting', dispatched_by: 'w-run' })
      expect(liveCrewWorkers(slots, '')).toEqual([])
    })
    it('merges under the route\'s rows, which win where both name a key', () => {
      const listed = [{ key: 'w-run', title: 'Runner', agent: 'kirocrew-worker', status: 'idle', group: 'done', last_activity: '', ledger_item: 'it_1', created_by: 'root' }] as const
      const merged = mergeCrewWorkers([...listed], liveCrewWorkers(slots, 'root'))
      expect(merged.map(r => [r.key, r.group])).toEqual([['w-run', 'done'], ['w-ask', 'approval'], ['w-sub', 'waiting']])
      expect(mergeCrewWorkers(undefined, liveCrewWorkers(slots, 'root')).map(r => r.key)).toEqual(['w-run', 'w-ask', 'w-sub'])
    })
  })

  describe('sub-conductors', () => {
    const w = (key: string, dispatched_by?: string) => ({ key, title: '', agent: '', status: 'idle', group: 'working', last_activity: '', ledger_item: '', created_by: '', dispatched_by }) as CrewWorker

    it('names a worker\'s dispatcher only when it is neither the root nor itself', () => {
      expect(crewSubDispatcher(w('a', 'root'), 'root')).toBe('')
      expect(crewSubDispatcher(w('a', 'a'), 'root')).toBe('')
      expect(crewSubDispatcher(w('a'), 'root')).toBe('')
      expect(crewSubDispatcher(w('a', 'sub'), 'root')).toBe('sub')
    })

    it('puts a sub-conductor\'s crew right under it and keeps the server order otherwise', () => {
      const rows = [w('x', 'root'), w('c1', 'sub'), w('sub', 'root'), w('c2', 'sub'), w('y')]
      expect(orderUnderDispatcher(rows, 'root').map(r => r.key)).toEqual(['x', 'sub', 'c1', 'c2', 'y'])
    })

    it('a worker whose dispatcher is not in the group stays a top row', () => {
      const rows = [w('c1', 'elsewhere'), w('a', 'root')]
      expect(orderUnderDispatcher(rows, 'root').map(r => r.key)).toEqual(['c1', 'a'])
    })

    it('keeps every row through a dispatcher cycle', () => {
      const rows = [w('p', 'q'), w('q', 'p'), w('z', 'root')]
      expect(orderUnderDispatcher(rows, 'root').map(r => r.key).sort()).toEqual(['p', 'q', 'z'])
      expect(orderUnderDispatcher(rows, 'root')).toHaveLength(3)
    })

    it('every tone and label key is set for every group', () => {
      for (const g of CREW_GROUP_ORDER) {
        expect(CREW_GROUP_TONE[g]).toMatch(/^crew-tone-/)
        expect(CREW_GROUP_LABEL_KEY[g]).toMatch(g === 'interrupted' ? /^pages\.chat\.recoveryCard\.turn_interrupted$/ : /^commandCenter\.worker_group_/)
      }
      // The ghost stack has no words: only approval may wear the approval tone.
      expect(CREW_GROUP_ORDER.filter(g => CREW_GROUP_TONE[g] === CREW_GROUP_TONE.approval)).toEqual(['approval'])
    })
  })

  it('summarizes the API groups, approval first, and counts only approvals for the person', () => {
    const w = (group: CrewWorker['group']) => ({ key: group, title: '', agent: '', status: 'idle', group, last_activity: '', ledger_item: '', created_by: '' }) as CrewWorker
    expect(summarizeCrewWorkers([w('done'), w('with_conductor'), w('approval'), w('waiting')]))
      .toEqual({ groups: ['approval', 'with_conductor', 'waiting', 'done'], approval: 1, done: 1, total: 4 })
  })

  it('counts a root row\'s workers as working, waiting and needs you, zero buckets left out', () => {
    // Mixed: a question with the conductor is waiting, not running; done is not counted.
    // Needs you first: a narrow row drops the last count, never the urgent one.
    expect(crewRowCounts(['approval', 'working', 'with_conductor', 'waiting', 'done'])).toEqual([
      { bucket: 'needs_you', group: 'approval', count: 1 },
      { bucket: 'working', group: 'working', count: 1 },
      { bucket: 'waiting', group: 'waiting', count: 2 },
    ])
    // Only workers held with their conductor: nothing is running.
    expect(crewRowCounts(['with_conductor', 'with_conductor'])).toEqual([
      { bucket: 'waiting', group: 'waiting', count: 2 },
    ])
    expect(crewRowCounts(['waiting', 'approval', 'approval'])).toEqual([
      { bucket: 'needs_you', group: 'approval', count: 2 },
      { bucket: 'waiting', group: 'waiting', count: 1 },
    ])
    // A worker whose turn was interrupted is not moving: it counts as waiting.
    expect(crewRowCounts(['interrupted', 'waiting', 'working'])).toEqual([
      { bucket: 'working', group: 'working', count: 1 },
      { bucket: 'waiting', group: 'waiting', count: 2 },
    ])
    // No workers, or every worker finished: nothing to show.
    expect(crewRowCounts([])).toEqual([])
    expect(crewRowCounts(['done', 'done'])).toEqual([])
  })
})

describe('liveMateWorkers', () => {
  it("lists a mate's stamped sessions at any depth, never the mate, a peer's row or one that left its tree", () => {
    const rows = [
      { key: 'dm-ada' },
      { key: 'c1', created_by: 'dm-ada', mate_root: 'dm-ada', running: true },
      { key: 'adopted', created_by: 'dm-ada' },
      { key: 'g1', created_by: 'c1', mate_root: 'dm-ada', pending_approval: true },
      { key: 'p1', created_by: 'dm-ada', mate_root: 'dm-ada', peer_id: 'peer' },
      { key: 'other', created_by: 'dm-bob', mate_root: 'dm-bob' },
    ]
    const out = liveMateWorkers(rows, 'dm-ada')
    expect(out.map(w => [w.key, w.group])).toEqual([['c1', 'working'], ['g1', 'approval']])
    expect(liveMateWorkers(rows, '')).toEqual([])
  })
})

describe('live worker rows', () => {
  it('reads one status for a row on the Crew tab and the mate tab', () => {
    const row = { key: 'w', running: true, needs_input: true, crew_root: 'r', mate_root: 'r' }
    expect(liveMateWorkers([row], 'r')[0]).toEqual(liveCrewWorkers([row], 'r')[0])
  })
})

describe("a worker's own question and its run's wait", () => {
  // The worker's turn runs while a workflow step it started waits on a person: the
  // row's needs_input counts the run's wait, own_needs_input does not, and the
  // worker list's status reads the second (crew_worker_status._status).
  const runWait = { key: 'w', crew_root: 'r', mate_root: 'r', running: true, needs_input: true, own_needs_input: false }

  it("reads a running worker whose run waits as working, as the worker list does", () => {
    expect(crewWorkerGroupOfRow(runWait)).toBe('working')
    expect(liveCrewWorkers([runWait], 'r')[0]).toMatchObject({ status: 'working', group: 'working' })
    expect(liveMateWorkers([runWait], 'r')[0]).toMatchObject({ status: 'working', group: 'working' })
  })

  it('reads its own question as asking', () => {
    const own = { ...runWait, own_needs_input: true }
    expect(crewWorkerGroupOfRow(own)).toBe('with_conductor')
    expect(liveCrewWorkers([own], 'r')[0]).toMatchObject({ status: 'asking', group: 'with_conductor' })
  })

  it('reads needs_input from a gateway that sends no own_needs_input', () => {
    const older = { key: 'w', crew_root: 'r', running: true, needs_input: true }
    expect(crewWorkerGroupOfRow(older)).toBe('with_conductor')
    expect(liveCrewWorkers([older], 'r')[0]).toMatchObject({ status: 'asking', group: 'with_conductor' })
  })
})

describe('app wake rows', () => {
  const wake = { key: 'resp-g-w1', agent: 'ada', running: true }

  it('takes a running wake of the same Bot only', () => {
    expect(isWakeOf(wake, 'ada')).toBe(true)
    expect(isWakeOf(wake, 'bob')).toBe(false)
    expect(isWakeOf(wake, '')).toBe(false)
    expect(isWakeOf({ ...wake, key: 'resp-g-1a2b' }, 'ada')).toBe(false)
    expect(isWakeOf({ ...wake, key: 'resp-w9f' }, 'ada')).toBe(true)
    expect(isWakeOf({ ...wake, peer_id: 'p1' }, 'ada')).toBe(false)
    expect(isWakeOf({ ...wake, running: false }, 'ada')).toBe(false)
  })

  it('titles a wake row with the fallback app label and keeps it out of the mate_root list', () => {
    expect(liveMateWorkers([wake], 'dm-ada')).toEqual([])
    const [row] = liveWakeWorkers([wake, { key: 'chat-1', agent: 'ada', mate_root: 'dm-ada' }], 'dm-ada')
    expect(row).toMatchObject({ key: 'resp-g-w1', title: 'app', woken_by: 'app', status: 'working', group: 'working' })
    expect(liveWakeWorkers([wake], 'dm-ada')).toHaveLength(1)
  })
})
