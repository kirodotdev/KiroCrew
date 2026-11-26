import { describe, expect, it } from 'vitest'

import { kasControls, kasRow } from '../../../test/kasFixtures'
import { runCardDetail } from './KasTaskRunnerRuns'

const NOW = Date.parse('2026-10-16T12:00:00Z')

describe('runCardDetail', () => {
  it('names the step count and the step a running run is on', () => {
    // Given: a running run on its Review step, one of three steps done
    const row = kasRow()
    // When / Then: the line reads the count, then the step
    expect(runCardDetail(row, NOW)).toBe('Step 1/3 · Review')
  })

  it('names what a run waiting on the person asks', () => {
    // Given: a run whose Review step waits for an answer, and one whose step waits for an approval
    const blocking = { nodeId: 'review', label: 'Review', sessionId: 's-review', toolCallId: null }
    const asks = kasRow({ blocking: { ...blocking, kind: 'question' }, controls: kasControls({ needsAttention: true }) })
    const approves = kasRow({ blocking: { ...blocking, kind: 'permission' }, controls: kasControls({ needsAttention: true }) })
    // When / Then: each line says what the step waits for
    expect(runCardDetail(asks, NOW)).toBe('Waiting for an answer: Review')
    expect(runCardDetail(approves, NOW)).toBe('Waiting for approval: Review')
  })

  it('names the watch a run waits on, and why a paused run stopped', () => {
    // Given: a run on its "ci" watch with nothing else running, and a run paused with a reason
    const watching = kasRow({
      activeSteps: [],
      stepsCompleted: 1,
      stepsTotal: 3,
      waitingOnWatch: true,
      currentNodeId: 'ci',
      nodes: [{ ...kasRow().nodes[0], id: 'ci', path: 'ci', type: 'watch', label: 'ci', status: 'running' }],
    })
    const paused = kasRow({
      status: 'paused',
      activeSteps: [],
      pauseReason: 'Paused by you',
      controls: kasControls({ display: 'paused', primary: 'resume' }),
    })
    // When / Then: the watch, and the reason, without a step count
    expect(runCardDetail(watching, NOW)).toBe('Waiting on ci')
    expect(runCardDetail(paused, NOW)).toBe('Paused by you')
  })

  it('reads a finished run as its step count and how long it ran, or the step it failed at', () => {
    // Given: a run that completed its three steps in 3m 40s, and one that failed at Fix after 2m 51s
    const ran = { createdAt: '2026-10-16T10:00:00Z', activeSteps: [], completedSteps: 3, totalSteps: 3 }
    const completed = kasRow({ ...ran, status: 'completed', endedAt: '2026-10-16T10:03:40Z', controls: kasControls({ display: 'completed' }) })
    const base = kasRow()
    const failedNodes = [base.nodes[0], { ...base.nodes[1], status: 'failed', children: [{ ...base.nodes[1].children[1], status: 'failed' }] }]
    const failed = kasRow({ ...ran, status: 'failed', endedAt: '2026-10-16T10:02:51Z', nodes: failedNodes, controls: kasControls({ display: 'failed' }) })
    // When / Then: the count and the duration, or the failed step and the duration
    expect(runCardDetail(completed, NOW)).toBe('Step 3/3 · 3m 40s')
    expect(runCardDetail(failed, NOW)).toBe('Failed at Fix · 2m 51s')
  })
})
