/**
 * A tab whose turns run on a linked session owns the workflow runs it starts.
 *
 * A cron job's tab `cron-<id>` runs its turns on `cron:<id>`, and a channel-born
 * tab `slack_<ts>` on `slack:<ts>` (the slot row's `linked_session_key`). A run
 * records its caller's session key, so its `session_key` is the linked key, not
 * `dashboard:<slot>`. The progress bar, the Activity Workflows list and the poll
 * cadence scope runs with `runBelongsToSlot`; the sidebar spinner, the board
 * lane and the close gate look a slot up in the running-run map by
 * `slotRunKeys`.
 */
import { describe, it, expect } from 'vitest'
import { runBelongsToSlot, slotRunKeys } from '../components/workflows/runModel'
import { closeBusyReasons } from '../lib/closeBusyGate'
import { laneExtrasFor, type LaneSignals } from '../pages/chat-sidebar/board'
import { createTestStore } from './helpers'
import type { RootState } from '../store'

const TS = '1785370133.085469'

describe('runBelongsToSlot with a linked session key', () => {
  it('a cron tab owns a run its linked session started', () => {
    expect(runBelongsToSlot('cron:job1', 'cron-job1', 'cron:job1')).toBe(true)
  })

  it('a channel-born tab owns a run its linked session started', () => {
    expect(runBelongsToSlot(`slack:${TS}`, `slack_${TS}`, `slack:${TS}`)).toBe(true)
  })

  it('an ordinary chat still owns its dashboard run', () => {
    expect(runBelongsToSlot('dashboard:chat-1', 'chat-1')).toBe(true)
    expect(runBelongsToSlot('dashboard:chat-1', 'chat-1', null)).toBe(true)
  })

  it("a cron tab does not own another job's or chat's run", () => {
    expect(runBelongsToSlot('cron:job2', 'cron-job1', 'cron:job1')).toBe(false)
    expect(runBelongsToSlot('dashboard:chat-1', 'cron-job1', 'cron:job1')).toBe(false)
  })

  it('a run with no session key belongs to no tab', () => {
    expect(runBelongsToSlot('', 'cron-job1', 'cron:job1')).toBe(false)
  })
})

describe('slotRunKeys', () => {
  it('names the slot and its linked session, normalized', () => {
    expect(slotRunKeys('cron-job1', 'cron:job1')).toEqual(['cron-job1', 'cron:job1'])
    expect(slotRunKeys('chat-1', 'dashboard:chat-1')).toEqual(['chat-1'])
    expect(slotRunKeys('chat-1')).toEqual(['chat-1'])
  })
})

function stateWithCronRun(runSessionKey: string): RootState {
  return createTestStore({
    dashboard: {
      slots: [{ key: 'cron-job1', title: 'Job', messages: 1, running: false, linked_session_key: 'cron:job1' }],
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: 'cron-job1',
      slotHistory: [],
      workflowRuns: { wf_1: { run_id: 'wf_1', name: 'w', status: 'running', sessionKey: runSessionKey } },
    } as unknown as RootState['chat'],
  }).getState()
}

describe('spinner lookups for a cron tab', () => {
  it('the close gate counts a run its linked session started', () => {
    expect(closeBusyReasons(stateWithCronRun('cron:job1'), 'cron-job1')).toContain('workflow')
    expect(closeBusyReasons(stateWithCronRun('cron:job2'), 'cron-job1')).not.toContain('workflow')
  })

  it('the board lane counts a run its linked session started', () => {
    const sig: LaneSignals = {
      subagentStartedCounts: {},
      subagentApprovalCounts: {},
      workflowActiveSet: new Set(['cron:job1']),
      automationRunningSet: new Set(),
    }
    expect(laneExtrasFor('cron-job1', sig, 'cron:job1').workflowActive).toBe(true)
    expect(laneExtrasFor('cron-job2', sig, 'cron:job2').workflowActive).toBe(false)
  })
})
