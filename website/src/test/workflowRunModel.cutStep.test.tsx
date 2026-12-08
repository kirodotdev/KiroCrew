/**
 * A host run's step a pause or a gateway restart cut has no `agent_finished`, and the
 * resume runs that step again under the same agent id. The cut attempt's row must read
 * stopped, and the phase verdicts must follow the retry, in the run tree and the graph.
 */
import { act } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import WorkflowRunTree from '../components/workflows/WorkflowRunTree'
import { buildGraph } from '../components/workflows/planModel'
import { agentState, groupByPhase, type WfEvent } from '../components/workflows/runModel'
import { i18next, initI18n } from '../i18n/all'
import { renderWithProviders } from './helpers'

afterEach(async () => {
  await act(async () => {
    await i18next.changeLanguage('en')
  })
})

let seq = 0
function ev(type: string, data: Record<string, unknown>): WfEvent {
  seq += 1
  return { run_id: 'wf_cut', seq, ts: '2026-12-05T00:00:00.000Z', type, data }
}

const phase = () => ev('phase_started', { title: 'Execution' })
const start = (id: string) => ev('agent_started', { agent_id: id, label: id, phase: 'Execution' })
const finish = (id: string, ok: boolean) => ev('agent_finished', { agent_id: id, result_summary: '', ok })

/** Step one finishes, step two starts and is cut, then `retries` resume it in turn. */
function cutThenResumed(...retries: Array<'cut' | boolean>): WfEvent[] {
  const events = [phase(), start('s1'), finish('s1', true), start('s2')]
  for (const retry of retries) {
    events.push(phase(), start('s2'))
    if (retry !== 'cut') events.push(finish('s2', retry))
  }
  return events
}

const states = (events: WfEvent[], status: string) =>
  groupByPhase(events).flatMap(p => p.agents.map(a => agentState(a, status)))

describe('a step a restart or a pause cut', () => {
  it('reads stopped while its retry runs, and the phase still runs', () => {
    const events = cutThenResumed('cut')
    expect(states(events, 'running')).toEqual(['ok', 'stopped', 'running'])
    expect(buildGraph(null, events, 'running').phases[0].state).toBe('running')
  })

  it('stays stopped once its retry finished ok, and the phase reads ok', () => {
    const events = cutThenResumed(true)
    expect(states(events, 'running')).toEqual(['ok', 'stopped', 'ok'])
    expect(states(events, 'finished')).toEqual(['ok', 'stopped', 'ok'])
    expect(buildGraph(null, events, 'running').phases[0].state).toBe('ok')
    expect(buildGraph(null, events, 'finished').phases[0].state).toBe('ok')
  })

  it('lets a failed retry fail the phase', () => {
    const events = cutThenResumed(false)
    expect(states(events, 'running')).toEqual(['ok', 'stopped', 'failed'])
    expect(buildGraph(null, events, 'running').phases[0].state).toBe('failed')
  })

  it('stops every attempt two restarts in a row cut', () => {
    const events = cutThenResumed('cut', true)
    expect(states(events, 'running')).toEqual(['ok', 'stopped', 'stopped', 'ok'])
    expect(buildGraph(null, events, 'running').phases[0].state).toBe('ok')
  })

  it('leaves a run with no cut step as it was', () => {
    const events = [phase(), start('s1'), finish('s1', true), start('s2')]
    expect(states(events, 'running')).toEqual(['ok', 'running'])
    expect(groupByPhase(events)[0].agents.some(a => a.stopped)).toBe(false)
  })

  it('never stops a finished attempt when the same id starts again', () => {
    for (const ok of [true, false]) {
      const events = [phase(), start('s1'), finish('s1', ok), start('s1'), finish('s1', true)]
      expect(states(events, 'running')).toEqual([ok ? 'ok' : 'failed', 'ok'])
    }
  })

  it('draws the phase header from the retry in the run tree', async () => {
    await initI18n()
    const { container } = renderWithProviders(
      <WorkflowRunTree events={cutThenResumed(true)} status="running" />,
    )
    const header = container.querySelector('button[aria-expanded]')
    expect(header?.querySelector('.text-ok')).not.toBeNull()
    expect(header?.querySelector('.animate-spin')).toBeNull()
    expect(container.querySelectorAll('li .animate-spin')).toHaveLength(0)
  })
})
