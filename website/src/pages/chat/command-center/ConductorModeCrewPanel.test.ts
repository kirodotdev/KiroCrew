/**
 * The conductor mode Status view's pure helpers: the Overview's goal and "Done when"
 * lines, the milestone state rule, the Recap rule (the session summary only when
 * it is about goal progress, else the milestone sentence) and the List's tree depth.
 */
import { describe, it, expect, vi } from 'vitest'
import type { CrewWorker } from '../../../types'
import type { WorkBoardItem } from '../../../api/crewBoard'
import type { SessionSummary } from '../../../types/sessionSummary'
import { CREW_BOARD_EXPANDED_KEY, conductorModeRecap, crewAncestors, crewRowOpen, crewTree, CONDUCTOR_MILESTONES_SORT_KEY, doneWhen, firstSentence, goalDoneWhen, MILESTONE_SORT_LABEL_KEY, MILESTONE_SORTS, milestonesByDispatch, readMilestoneSort, searchMilestones, sortMilestones, goalScope, goalSentence, latestChange, milestoneSentence, milestoneState, personAsks, readCrewBoardExpanded, summaryRecap, visibleCrewRows, type CrewTreeNode } from './ConductorModeCrewPanel'

const item = (over: Partial<WorkBoardItem>): WorkBoardItem => ({
  schema: 1, item_id: 'it_1', title: 'Menu', acceptance: { kind: 'human_approval' }, state: 'open', verdict: null,
  decision: '', round: 1, fails: 0, status: null, summary: '', artifacts: {}, pr: null, last_report_at: null,
  created_at: '2026-10-30T00:00:00Z', closed_at: null, decided_at: null, orphaned: false, stale: false,
  acceptance_concrete: true, outstanding: false, terminal: false, alive: 'idle', events: [],
  // The conductor's current ask: without one a person-reason report stays the conductor's.
  ask: { what: 'Pick one', why: '', options: [], pick: '', pick_why: '', written_at: '2026-10-30T00:06:00Z' }, ...over,
})

const worker = (key: string, by: string): CrewWorker => ({
  key, title: key, agent: 'kirocrew-worker', status: 'idle', group: 'working', last_activity: '', ledger_item: '',
  created_by: by, dispatched_by: by,
})

const summary = (line: string): SessionSummary => ({
  enabled: true, stale: false, constraints: [], generated_at: 1, user_turns: 3, last_activity: null,
  intents: [{ title: 'Launch', initial_intent: '', progress: [line], next_steps: [], ranges: [[1, 3]], status: 'active', verified: null, state: 'in-progress', last_touched_turn: 3, origin_turn: 1 }],
})

describe('firstSentence', () => {
  it('answers a repeat of a text the same as its first ask', () => {
    const text = 'Ran the  tests.\nAll green now.'
    expect(firstSentence(text)).toBe('Ran the tests.')
    expect(firstSentence(text)).toBe('Ran the tests.')
    expect(firstSentence('  no stop here  ')).toBe('no stop here')
    expect(firstSentence('')).toBe('')
  })

  it('does not normalize a text it has already answered', () => {
    const text = 'Seen   once. Then more.'
    expect(firstSentence(text)).toBe('Seen once.')
    const replace = vi.spyOn(String.prototype, 'replace')
    try {
      expect(firstSentence(text)).toBe('Seen once.')
      expect(replace).not.toHaveBeenCalled()
      expect(firstSentence('A new  one. Yes.')).toBe('A new one.')
      expect(replace).toHaveBeenCalled()
    } finally {
      replace.mockRestore()
    }
  })

  it('keeps answering past the cache bound', () => {
    for (let i = 0; i < 2100; i++) expect(firstSentence(`Item ${i}. More.`)).toBe(`Item ${i}.`)
    expect(firstSentence('Item 5. More.')).toBe('Item 5.')
  })
})

describe('Overview', () => {
  it('takes the first sentence of the goal and drops parentheticals', () => {
    expect(goalSentence('Plan a small tea shop launch (UI review demo). Then more.')).toBe('Plan a small tea shop launch.')
  })

  it('keeps a long goal whole: the Overview wraps it', () => {
    const long = 'Plan a small tea shop launch for next month with a drinks menu and an opening poem and a price list and a sign for the door.'
    expect(goalSentence(`${long} Then more.`)).toBe(long)
  })

  it('reads the goal\'s own Done when to its sentence end, not to a dot inside a number', () => {
    expect(goalDoneWhen('Speed up replies. Done when: a reply takes 0.63 s or less on Linux. Plan: profile.')).toEqual({ at: 18, what: 'a reply takes 0.63 s or less on Linux' })
    expect(goalDoneWhen('Speed up replies. Done when the bench is green Plan: profile')?.what).toBe('the bench is green')
    expect(goalDoneWhen('Speed up replies.')).toBeNull()
  })

  it('reads the goal\'s latest Changed entry and its date', () => {
    const goal = 'Ship it. Done when: merged. Plan: a; b. Changed: 2026-11-12 09:00 first plan; 2026-11-14 10:20Z the owner added three tasks; one merged.'
    expect(latestChange(goal)).toEqual({ text: '2026-11-14 10:20Z the owner added three tasks; one merged', stamp: '2026-11-14 10:20Z', at: Date.parse('2026-11-14T10:20:00Z') })
    // Seconds and an offset keep the instant: a UTC stamp never reads as local time.
    expect(latestChange('Ship it. Changed: 2026-11-14T10:20:30Z review completed.')?.at).toBe(Date.parse('2026-11-14T10:20:30Z'))
    expect(latestChange('Ship it. Changed: 2026-11-14 18:20+08:00 review completed.')).toMatchObject({ stamp: '2026-11-14 18:20+08:00', at: Date.parse('2026-11-14T10:20:00Z') })
    expect(latestChange('Ship it. Changed: 2026-11-14T10:20:00.000Z review completed.')).toMatchObject({ stamp: '2026-11-14T10:20:00.000Z', at: Date.parse('2026-11-14T10:20:00Z') })
    expect(latestChange('Ship it. Changed: 2026-11-14 18:20:00.5+0800 review completed.')?.at).toBe(Date.parse('2026-11-14T10:20:00.500Z'))
    // A zone it cannot read gives no age rather than a wrong one.
    expect(latestChange('Ship it. Changed: 2026-11-14 10:20PST review completed.')).toMatchObject({ stamp: '', at: null })
    expect(latestChange('Ship it. Changed: 2026-11-14T10:20:30,5Z review completed.')).toMatchObject({ stamp: '', at: null })
    // A bare time carries no date, so no age is drawn from it.
    expect(latestChange('Ship it. Changed: 10:20 re-planned.')).toEqual({ text: '10:20 re-planned', stamp: '', at: null })
    expect(latestChange('Ship it. Changed: re-planned after the review.')?.text).toBe('re-planned after the review')
    // No Changed entry yet: nothing to show.
    expect(latestChange('Ship it. Done when: merged.')).toBeNull()
    expect(latestChange('Ship it. Changed: ')).toBeNull()
  })

  it('reads a stated scope and nothing else', () => {
    expect(goalScope('Fix the login. Scope: backend only, no test deletions.')).toBe('backend only, no test deletions')
    expect(goalScope('Fix the login.')).toBe('')
  })

  it('merges one checkable acceptance kind into one sentence', () => {
    expect(doneWhen([item({ acceptance: { kind: 'pr_merged' } }), item({ acceptance: { kind: 'pr_merged' } })])).toBe('Done when all 2 PRs are merged.')
    expect(doneWhen([item({ acceptance: { kind: 'file' } }), item({})])).toBe('Done when 1 file check passes and you approve the rest.')
  })

  it('falls back to the approval sentence when nothing can be merged', () => {
    expect(doneWhen([item({})])).toBe('Done when you approve the result.')
    expect(doneWhen([item({ acceptance: { kind: 'file' } }), item({ acceptance: { kind: 'pr_checks' } })])).toBe('Done when you approve the result.')
    expect(doneWhen([])).toBe('Done when you approve the result.')
  })
})

describe('Done when, the rest', () => {
  it('drops "you approve the rest" once the other items are finished', () => {
    expect(doneWhen([item({ acceptance: { kind: 'file' } }), item({ state: 'accepted' })])).toBe('Done when 1 file check passes.')
  })
})

describe('Done when, file kinds', () => {
  it('names a file check without saying written, so an absent-file bar is not inverted', () => {
    const line = doneWhen([item({ acceptance: { kind: 'file', path: 'obsolete.txt', exists: false } as never })])
    expect(line).toBe('Done when 1 file check passes.')
  })
})

describe('milestoneState', () => {
  const R = { last_report_at: '2026-10-30T01:00:00Z' }
  const ANSWERED = { decided_at: '2026-10-30T01:05:00Z', last_report_at: '2026-10-30T01:00:00Z' }

  it('needs you: a pending approval, even above an earlier done report', () => {
    expect(milestoneState(item({ status: 'done' }), true)).toBe('needs_you')
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', alive: 'running', awaits_person: false }), true)).toBe('needs_you')
  })

  it('needs you: a blocked or question report whose reason names a person', () => {
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', ...R }), false)).toBe('needs_you')
    expect(milestoneState(item({ status: 'question', reason: 'approval', outstanding: true, ...R }), false)).toBe('needs_you')
    // Once the conductor answered, it is no longer on the person.
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', ...ANSWERED }), false)).toBe('waiting')
  })

  it('compares stamps as instants, so an older decision in another offset does not answer a newer report', () => {
    // 06:00-07:00 is 13:00Z, an hour AFTER the 12:00Z decision; as strings it sorts before.
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', decided_at: '2026-11-02T12:00:00+00:00', last_report_at: '2026-11-02T06:00:00-07:00' }), false)).toBe('needs_you')
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', decided_at: '2026-11-02T14:00:00+00:00', last_report_at: '2026-11-02T06:00:00-07:00' }), false)).toBe('waiting')
    // A decision stamp that does not parse answers nothing.
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', decided_at: 'not a date', last_report_at: '2026-11-02T06:00:00Z' }), false)).toBe('needs_you')
  })

  it('needs you ends once the person answered through the composer (a steer)', () => {
    const report = { id: 'e1', ts: '2026-10-30T01:00:00Z', item_id: 'it_1', kind: 'report' as const, status: 'blocked' as const, text: '' }
    const steer = { id: 'e2', ts: '2026-10-30T01:02:00Z', item_id: 'it_1', kind: 'steer' as const, status: null, text: '' }
    // A question: the board's `outstanding` already counts the steer.
    expect(milestoneState(item({ status: 'question', reason: 'needs_human', outstanding: false, ...R }), false)).toBe('waiting')
    expect(milestoneState(item({ status: 'question', reason: 'needs_human', outstanding: false, alive: 'running', ...R }), false)).toBe('running')
    // A blocked report: a steer after the newest report answers it.
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', events: [report, steer], ...R }), false)).toBe('waiting')
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', events: [steer, { ...report, ts: '2026-10-30T01:03:00Z' }], ...R }), false)).toBe('needs_you')
  })

  it('waiting: a question or blocked report the conductor still owns is not needs you', () => {
    expect(milestoneState(item({ status: 'question', outstanding: true, ...R }), false)).toBe('waiting')
    expect(milestoneState(item({ status: 'blocked', ...R }), false)).toBe('waiting')
  })

  it('waiting: an idle session after progress or an answered report', () => {
    expect(milestoneState(item({ status: 'progress', ...R }), false)).toBe('waiting')
  })

  it('running: background work on a current board keeps a stale-looking worker moving', () => {
    // The board's `alive` counts sub-agents, workflows and the turn alike.
    expect(milestoneState(item({ status: 'progress', alive: 'running', awaits_person: false, ...R }), false)).toBe('running')
  })

  it("needs you: a current board's awaits_person decides the report, whatever alive says", () => {
    const asks = { status: 'blocked' as const, reason: 'needs_human', ...R }
    // Background work: `alive` running, but no model turn, so the board still asks the person.
    expect(milestoneState(item({ ...asks, alive: 'running', awaits_person: true }), false)).toBe('needs_you')
    expect(milestoneState(item({ ...asks, status: 'question', outstanding: true, alive: 'running', awaits_person: true }), false)).toBe('needs_you')
    // A real model turn: the board read it and stopped asking.
    expect(milestoneState(item({ ...asks, alive: 'running', awaits_person: false }), false)).toBe('running')
    // Answered on the board: the conductor owns it again.
    expect(milestoneState(item({ ...asks, ...ANSWERED, awaits_person: false }), false)).toBe('waiting')
    // A tool approval of the item's member outranks the board.
    expect(milestoneState(item({ ...asks, alive: 'running', awaits_person: false }), true)).toBe('needs_you')
  })

  it('needs you: an older board without awaits_person falls back to alive as the turn', () => {
    const asks = { status: 'blocked' as const, reason: 'needs_human', ...R }
    expect(milestoneState(item(asks), false)).toBe('needs_you')
    expect(milestoneState(item({ ...asks, alive: 'running' }), false)).toBe('running')
  })

  it('running: an idle worker whose own loop will wake it (waiting on CI)', () => {
    expect(milestoneState(item({ status: 'progress', looping: true, ...R }), false)).toBe('running')
    // A report the conductor still owes an answer, or one on the person, keeps its state.
    expect(milestoneState(item({ status: 'blocked', looping: true, ...R }), false)).toBe('waiting')
    expect(milestoneState(item({ status: 'blocked', reason: 'needs_human', looping: true, ...R }), false)).toBe('needs_you')
    expect(milestoneState(item({ status: 'progress', looping: true }), true)).toBe('needs_you')
  })

  it('quiet: the board stale flag on a chat that is still there, not stuck', () => {
    expect(milestoneState(item({ status: 'progress', stale: true, ...R }), false)).toBe('quiet')
    expect(milestoneState(item({ status: 'progress', stale: true, alive: 'closed' }), false)).toBe('stuck')
    // No report yet, even past the window and with no worker bound (the board
    // reads that as closed): Not started, never stuck.
    expect(milestoneState(item({ status: null, stale: true }), false)).toBe('next')
    expect(milestoneState(item({ status: null, stale: true, alive: 'closed' }), false)).toBe('next')
    expect(milestoneState(item({ status: 'blocked', ...ANSWERED }), false)).toBe('waiting')
    expect(milestoneState(item({ status: 'question', outstanding: false, ...ANSWERED }), false)).toBe('waiting')
  })

  it('stuck: a closed session on an open report, or an orphaned board', () => {
    expect(milestoneState(item({ status: 'progress', alive: 'closed' }), false)).toBe('stuck')
    expect(milestoneState(item({ status: 'blocked', alive: 'closed', ...R }), false)).toBe('stuck')
    expect(milestoneState(item({ status: 'progress', orphaned: true, ...R }), false)).toBe('stuck')
    // An orphaned board (conductor tab closed) flags every open item: a done
    // report or an unstarted item is not stuck.
    expect(milestoneState(item({ status: 'done', orphaned: true, ...R }), false)).toBe('done')
    expect(milestoneState(item({ status: null, orphaned: true }), false)).toBe('next')
    expect(milestoneState(item({ status: 'done', stale: true, ...R }), false)).toBe('done')
  })

  it('running: a live turn, even after a done report or an answered one', () => {
    expect(milestoneState(item({ status: 'done', alive: 'running' }), false)).toBe('running')
    expect(milestoneState(item({ status: 'progress', alive: 'running' }), false)).toBe('running')
    expect(milestoneState(item({ status: 'blocked', alive: 'running', ...ANSWERED }), false)).toBe('running')
  })

  it('done and next: as before', () => {
    expect(milestoneState(item({ state: 'accepted' }), false)).toBe('done')
    expect(milestoneState(item({ status: 'done' }), false)).toBe('done')
    expect(milestoneState(item({ status: null }), false)).toBe('next')
    expect(milestoneState(item({ status: null, alive: 'closed' }), false)).toBe('next')
  })

  it('an accepted milestone whose session works again reads as running until it stops', () => {
    // A comment on a doc the milestone made wakes its session after the accept.
    const accepted = { state: 'accepted' as const, terminal: true, status: 'done' as const }
    expect(milestoneState(item({ ...accepted, alive: 'running' }), false)).toBe('running')
    expect(milestoneState(item({ ...accepted, alive: 'idle' }), true)).toBe('needs_you')
    expect(milestoneState(item({ ...accepted, alive: 'idle' }), false)).toBe('done')
    expect(milestoneState(item({ ...accepted, alive: 'closed' }), false)).toBe('done')
  })

  it('a rejected or abandoned item is not done, whatever its last report said', () => {
    expect(milestoneState(item({ status: 'question', outstanding: false, terminal: true, state: 'abandoned' }), false)).toBe('not_done')
    expect(milestoneState(item({ status: 'done', terminal: true, state: 'rejected' }), true)).toBe('not_done')
  })

  it('discussing: an open item whose worker hosts a discussion and is still there', () => {
    const talk = { status: 'progress' as const, discussion: { phase: 'talking' as const, round: 1 }, ...R }
    expect(milestoneState(item({ ...talk, alive: 'running' }), false)).toBe('discussing')
    expect(milestoneState(item({ ...talk, alive: 'idle' }), false)).toBe('discussing')
    // The person comes first.
    expect(milestoneState(item(talk), true)).toBe('needs_you')
  })

  it('discussing ends when the item closes, and a stalled host falls back to its plain state', () => {
    const talk = { status: 'progress' as const, discussion: { phase: 'talking' as const, round: 3 }, ...R }
    expect(milestoneState(item({ ...talk, state: 'accepted', terminal: true, alive: 'closed' }), false)).toBe('done')
    expect(milestoneState(item({ ...talk, state: 'abandoned', terminal: true }), false)).toBe('not_done')
    expect(milestoneState(item({ ...talk, stale: true }), false)).toBe('quiet')
    expect(milestoneState(item({ ...talk, alive: 'closed' }), false)).toBe('stuck')
    expect(milestoneState(item({ ...talk, orphaned: true }), false)).toBe('stuck')
    // No phase is no discussion.
    expect(milestoneState(item({ ...talk, discussion: { phase: '' } as never }), false)).toBe('waiting')
  })
})

describe('personAsks', () => {
  const ask = item({ status: 'blocked', reason: 'needs_human', awaits_person: true })

  it("is the board's awaits_person alone, whatever the worker's alive", () => {
    const other = item({ ...ask, item_id: 'it_other', awaits_person: false, alive: 'running' })
    expect(personAsks([{ ...ask, alive: 'running' }, other])).toEqual([{ ...ask, alive: 'running' }])
    // An older board carries no awaits_person: no card, the milestone still says Needs you.
    expect(personAsks([item({ ...ask, awaits_person: undefined })])).toEqual([])
  })

  it('keeps report asks out of the actual tool approval card stack', () => {
    expect(personAsks([ask], new Set([ask.item_id]))).toEqual([])
  })
})

describe('Recap', () => {
  const titles = ['Supplies list', 'Drinks menu']

  it('uses the summary line when it is about a milestone', () => {
    expect(summaryRecap(summary('The drinks menu is ready and the supplies list waits for a save.'), titles)).toBe('The drinks menu is ready and the supplies list waits for a save.')
  })

  it('rejects bookkeeping and lines that name no milestone', () => {
    expect(summaryRecap(summary('Tasks used: 8 of 20. The open-task limit was raised.'), titles)).toBe('')
    expect(summaryRecap(summary('Waiting for the person.'), titles)).toBe('')
    // A stale summary may name a state the milestones have moved past.
    expect(summaryRecap({ ...summary('The drinks menu is ready and the supplies list waits for a save.'), stale: true }, titles)).toBe('')
    expect(summaryRecap({ ...summary('The drinks menu is ready.'), enabled: false }, titles)).toBe('')
  })

  it('keeps real asks in the fallback Recap even before any workers exist', () => {
    const counts = { total: 0, done: 0, running: 0, approvals: 0, questions: 0 }
    expect(conductorModeRecap(counts, [], false)).toBe('The crew has not reported yet.')
    expect(conductorModeRecap(counts, ['Main'], false)).toContain('Main is waiting on you')
    expect(conductorModeRecap(counts, [], true)).toContain('a question for you is waiting on you')
  })

  it('builds the milestone sentence, counting the running ones instead of naming them', () => {
    expect(milestoneSentence(4, 8, ['Disk check', 'Decor team'], ['Launch-day checklist'])).toBe('4 of 8 done; Disk check and Decor team wait on you; 1 running.')
    expect(milestoneSentence(5, 6, [], [], ['Supplies list'])).toBe('5 of 6 done; Supplies list is stuck.')
    expect(milestoneSentence(4, 6, [], ['Poem', 'Menu'], ['Supplies list'], ['Drinks menu'])).toBe('4 of 6 done; Supplies list is stuck; Drinks menu has gone quiet; 2 running.')
  })
})

describe('crewTree', () => {
  const root = 'root'
  const g = (w: CrewWorker, group: CrewWorker['group']): CrewWorker => ({ ...w, group })
  const flat = (nodes: CrewTreeNode[]) => visibleCrewRows(nodes, () => true).map(n => `${n.w.key}@${n.depth}`)

  it('indents a member under its lead only when the lead is in the same list', () => {
    expect(flat(crewTree([worker('lead', root), worker('child', 'lead')], root))).toEqual(['lead@0', 'child@1'])
    expect(flat(crewTree([worker('child', 'lead')], root))).toEqual(['child@0'])
  })

  it('keeps ONE tree: a finished lead keeps its unfinished crew under it, and the reverse', () => {
    const nodes = crewTree([g(worker('lead', root), 'done'), worker('kid', 'lead'), worker('sub', root), g(worker('old', 'sub'), 'done')], root)
    expect(flat(nodes)).toEqual(['lead@0', 'kid@1', 'sub@0', 'old@1'])
    expect(nodes.map(n => n.allDone)).toEqual([false, false])
    expect(crewTree([g(worker('a', root), 'done'), g(worker('b', 'a'), 'done')], root)[0]).toMatchObject({ allDone: true, size: 2 })
  })

  it('counts each subtree: children, waiting on an approval, running', () => {
    const [lead] = crewTree([
      worker('lead', root), worker('sub', 'lead'), g(worker('ask', 'sub'), 'approval'), worker('run', 'sub'), g(worker('wait', 'lead'), 'waiting'),
    ], root)
    expect(lead.kids.map(k => k.w.key)).toEqual(['sub', 'wait'])
    expect(lead).toMatchObject({ needsYou: 1, running: 2, size: 5 })
    expect(lead.kids[0]).toMatchObject({ needsYou: 1, running: 1, size: 3 })
  })

  it('counts the members below a lead whose last turn got no reply, as the List groups them', () => {
    const [lead] = crewTree([
      worker('lead', root), g(worker('sub', 'lead'), 'interrupted'), g(worker('cut', 'sub'), 'interrupted'), g(worker('idle', 'lead'), 'waiting'),
    ], root)
    expect(lead).toMatchObject({ interrupted: 2, running: 0, needsYou: 0 })
    expect(lead.kids[0]).toMatchObject({ interrupted: 1 })
  })

  it('orders siblings by creation time, newest or oldest, and keeps the list order for default', () => {
    const at = (w: CrewWorker, created_at: number): CrewWorker => ({ ...w, created_at })
    const list = [at(worker('a', root), 20), at(worker('b', root), 30), at(worker('c', root), 10), at(worker('a1', 'a'), 2), at(worker('a2', 'a'), 3)]
    expect(flat(crewTree(list, root))).toEqual(['a@0', 'a1@1', 'a2@1', 'b@0', 'c@0'])
    expect(flat(crewTree(list, root, 'default'))).toEqual(['a@0', 'a1@1', 'a2@1', 'b@0', 'c@0'])
    expect(flat(crewTree(list, root, 'newest'))).toEqual(['b@0', 'a@0', 'a2@1', 'a1@1', 'c@0'])
    expect(flat(crewTree(list, root, 'oldest'))).toEqual(['c@0', 'a@0', 'a1@1', 'a2@1', 'b@0'])
  })

  it('puts a member with no creation time after the dated ones in either order, in list order', () => {
    const list = [worker('x', root), { ...worker('b', root), created_at: 5 }, { ...worker('z', root), created_at: 0 }, { ...worker('c', root), created_at: 9 }]
    expect(flat(crewTree(list, root, 'newest'))).toEqual(['c@0', 'b@0', 'x@0', 'z@0'])
    expect(flat(crewTree(list, root, 'oldest'))).toEqual(['b@0', 'c@0', 'x@0', 'z@0'])
  })

  it('does not reorder the list it is given', () => {
    const list = [{ ...worker('a', root), created_at: 1 }, { ...worker('b', root), created_at: 2 }]
    crewTree(list, root, 'newest')
    expect(list.map(w => w.key)).toEqual(['a', 'b'])
  })

  it('is cycle safe', () => {
    expect(flat(crewTree([worker('a', 'b'), worker('b', 'a')], root))).toEqual(['a@0', 'b@1'])
  })

  it('hides the crew of a folded row, and opens top-level rows by default', () => {
    const nodes = crewTree([worker('lead', root), worker('sub', 'lead'), worker('deep', 'sub')], root)
    expect(visibleCrewRows(nodes, n => crewRowOpen({}, n)).map(n => n.w.key)).toEqual(['lead', 'sub'])
    expect(visibleCrewRows(nodes, n => crewRowOpen({ sub: true }, n)).map(n => n.w.key)).toEqual(['lead', 'sub', 'deep'])
    expect(visibleCrewRows(nodes, n => crewRowOpen({ lead: false, sub: true }, n)).map(n => n.w.key)).toEqual(['lead'])
    // A lead on the way to the member on screen defaults to open; a stored choice still wins.
    expect(crewRowOpen({}, nodes[0].kids[0], true)).toBe(true)
    expect(crewRowOpen({ sub: false }, nodes[0].kids[0], true)).toBe(false)
  })

  it('names the leads above a member', () => {
    const nodes = crewTree([worker('lead', root), worker('sub', 'lead'), worker('deep', 'sub'), worker('other', root)], root)
    expect([...crewAncestors(nodes, 'deep')]).toEqual(['lead', 'sub'])
    expect([...crewAncestors(nodes, 'nobody')]).toEqual([])
    expect([...crewAncestors(nodes, null)]).toEqual([])
  })
})

describe('readCrewBoardExpanded', () => {
  it('reads its own key and drops what it cannot use', () => {
    localStorage.setItem(CREW_BOARD_EXPANDED_KEY, JSON.stringify({ a: true, b: false, c: 'yes', '': true }))
    expect(readCrewBoardExpanded()).toEqual({ a: true, b: false })
    localStorage.setItem(CREW_BOARD_EXPANDED_KEY, '[1]')
    expect(readCrewBoardExpanded()).toEqual({})
    localStorage.setItem(CREW_BOARD_EXPANDED_KEY, '{oops')
    expect(readCrewBoardExpanded()).toEqual({})
    localStorage.removeItem(CREW_BOARD_EXPANDED_KEY)
    expect(readCrewBoardExpanded()).toEqual({})
    expect(CREW_BOARD_EXPANDED_KEY).not.toBe('mc-sidebar-conductor-expanded')
  })
})

describe('milestone order', () => {
  it('orders the list by the instant each milestone was dispatched, across offsets', () => {
    // 10:00+02:00 is 08:00Z, before 09:30Z; as text it sorts after.
    const a = item({ item_id: 'a', created_at: '2026-12-07T09:30:00+00:00' })
    const b = item({ item_id: 'b', created_at: '2026-12-07T10:00:00+02:00' })
    const c = item({ item_id: 'c', created_at: '' })
    expect(milestonesByDispatch([a, b, c]).map(i => i.item_id)).toEqual(['c', 'b', 'a'])
  })

  // Dispatched in order 1-4; finished 2, 3, then 1 and 4 together (the shape of a real board).
  const row = (id: string, title: string, created: string, closed: string | null, report: string | null = null) =>
    ({ item: item({ item_id: id, title, state: 'accepted', created_at: created, closed_at: closed, last_report_at: report }) })
  const rows = [
    row('1', 'Vision doc', '2026-12-07T22:23:08Z', '2026-12-07T22:39:59Z'),
    row('2', 'plan review', '2026-12-07T22:23:17Z', '2026-12-07T22:27:34Z'),
    row('3', 'CI guardrails', '2026-12-07T22:23:27Z', null, '2026-12-07T22:34:51Z'),
    row('4', 'Market research', '2026-12-07T22:23:37Z', '2026-12-07T22:39:59Z'),
  ]
  const ids = (r: typeof rows) => r.map(x => x.item.item_id)

  it('auto keeps open rows in dispatch order and puts the latest finished closed row first', () => {
    expect(ids(sortMilestones(rows, 'auto', 'open'))).toEqual(['1', '2', '3', '4'])
    // 1 and 4 finished together: the stable sort keeps their dispatch order.
    expect(ids(sortMilestones(rows, 'auto', 'closed'))).toEqual(['1', '4', '3', '2'])
  })

  it('orders by start itself, whatever order the rows arrive in', () => {
    const shuffled = [rows[2], rows[0], rows[3], rows[1]]
    expect(ids(sortMilestones(shuffled, 'auto', 'open'))).toEqual(['1', '2', '3', '4'])
    expect(ids(sortMilestones(shuffled, 'started-asc', 'closed'))).toEqual(['1', '2', '3', '4'])
  })

  it('applies a chosen sort to every group alike', () => {
    for (const group of ['open', 'closed'] as const) {
      expect(ids(sortMilestones(rows, 'started-asc', group))).toEqual(['1', '2', '3', '4'])
      expect(ids(sortMilestones(rows, 'started-desc', group))).toEqual(['4', '3', '2', '1'])
      expect(ids(sortMilestones(rows, 'updated-desc', group))).toEqual(['1', '4', '3', '2'])
      expect(ids(sortMilestones(rows, 'updated-asc', group))).toEqual(['2', '3', '1', '4'])
      // Case-insensitive, as the session list's name sort is.
      expect(ids(sortMilestones(rows, 'name-asc', group))).toEqual(['3', '4', '2', '1'])
      expect(ids(sortMilestones(rows, 'name-desc', group))).toEqual(['1', '2', '4', '3'])
    }
  })

  it('reads a stored sort, and anything it does not know as auto', () => {
    localStorage.setItem(CONDUCTOR_MILESTONES_SORT_KEY, 'updated-asc')
    expect(readMilestoneSort()).toBe('updated-asc')
    localStorage.setItem(CONDUCTOR_MILESTONES_SORT_KEY, 'date-desc')
    expect(readMilestoneSort()).toBe('auto')
    localStorage.removeItem(CONDUCTOR_MILESTONES_SORT_KEY)
    expect(readMilestoneSort()).toBe('auto')
    expect(MILESTONE_SORTS.every(s => MILESTONE_SORT_LABEL_KEY[s])).toBe(true)
  })

  it('searches title, summary and PR number, keeping the given order', () => {
    const r = [
      { item: item({ item_id: 'a', title: 'Host bring-up', summary: 'dtctl shim on PATH', pr: 4 }) },
      { item: item({ item_id: 'b', title: 'Release v1.19.0', summary: 'Rebased the wizard', pr: 44 }) },
      { item: item({ item_id: 'c', title: 'ＷＩＺＡＲＤ polish', summary: '' }) },
    ]
    expect(searchMilestones(r, 'DTCTL').map(x => x.item.item_id)).toEqual(['a'])
    // Full-width letters fold to ASCII, as the Workers search does.
    expect(searchMilestones(r, 'wizard').map(x => x.item.item_id)).toEqual(['b', 'c'])
    expect(searchMilestones(r, '#4').map(x => x.item.item_id)).toEqual(['a', 'b'])
    expect(searchMilestones(r, '44').map(x => x.item.item_id)).toEqual(['b'])
    // "#" anchors at the number's first digit; a bare number matches anywhere in it.
    const prs = [112, 12, 120].map(n => ({ item: item({ item_id: `p${n}`, title: 'x', summary: '', pr: n }) }))
    expect(searchMilestones(prs, '#12').map(x => x.item.item_id)).toEqual(['p12', 'p120'])
    expect(searchMilestones(prs, '12').map(x => x.item.item_id)).toEqual(['p112', 'p12', 'p120'])
    expect(searchMilestones(r, '   ').map(x => x.item.item_id)).toEqual(['a', 'b', 'c'])
  })

  it('folds case the same way whatever the browser locale is', () => {
    // A Turkish-locale browser lowercases "I" to dotless "ı" through toLocaleLowerCase.
    const spy = vi.spyOn(String.prototype, 'toLocaleLowerCase').mockImplementation(function (this: string) {
      return String(this).replace(/I/g, 'ı').toLowerCase()
    })
    try {
      const r = [{ item: item({ item_id: 'ci', title: 'CI guardrails' }) }]
      expect(searchMilestones(r, 'ci').map(x => x.item.item_id)).toEqual(['ci'])
      expect(searchMilestones(r, 'CI').map(x => x.item.item_id)).toEqual(['ci'])
    } finally {
      spy.mockRestore()
    }
  })
})
