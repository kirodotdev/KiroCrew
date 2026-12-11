/**
 * How often the Runs view reads the open run's detail. A workflow run that has
 * ended cannot change, so the read that opened it answers it; a running or paused
 * run, and a host run (its host can retry it or edit its plan under the same id),
 * keep the 2 s poll, and so does any run while the list cannot be read or its own
 * last read failed; a run that leaves the list is read until its 404 is shown, then
 * not again. Counted on the real component, with fake timers and the dashboard's own
 * query client.
 */
import { QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../../api/client', () => ({ api: { promoteWorkflowRun: vi.fn() } }))

import { newQueryClient } from '../../api/queryClient'
import WorkflowsRuns, { type RunDetail, type RunStatus, type RunSummary } from './WorkflowsRuns'
import type { WfEvent } from './runModel'

const RUN_ID = 'wf_000001'
const RUN_NAME = 'per-step review'
const OTHER_RUN_ID = 'wf_000002'
const OTHER_RUN_NAME = 'recovery trigger'
const DETAIL_URL = `/api/workflows/runs/${RUN_ID}`
const CANCEL_URL = `/api/workflows/runs/${OTHER_RUN_ID}/cancel`
const PLAN_URL = `${DETAIL_URL}?plan=1`
const MINUTE_MS = 60_000
const RENDER_STEP_MS = 100
const POLLED_READS = 31
const ANSWER_CHARS = 1500
const CHECKPOINT_ERROR =
  'Workflow checkpoint could not be saved. Copy needed results before restart; ' +
  'check storage access and free space. A later checkpoint retries automatically.'
const SCRIPT =
  'META = {"name": "per-step review"}\n' +
  'async def workflow(ctx):\n' +
  "    ctx.phase('Review')\n" +
  '    answers = []\n' +
  "    for i in range(ctx.args['steps']):\n" +
  "        answers.append(await ctx.agent(f'review part {i}', label=f'part {i}'))\n" +
  "    ctx.log('all parts reviewed')\n" +
  "    return {'answers': answers}\n"

type ServedRun = RunDetail & {
  agent_results?: Record<string, string>
  partial_results?: Record<string, string>
}

function answer(i: number): string {
  const head = `review part ${i}: `
  return head + 'x'.repeat(ANSWER_CHARS - head.length)
}

/** What GET /api/workflows/runs/{id} answers for a run of `steps` agent calls. */
function runDetail(steps: number, status: RunStatus, driver: 'workflow' | 'taskrunner'): ServedRun {
  const answers = Array.from({ length: steps }, (_, i) => answer(i))
  const settled = Object.fromEntries(answers.map((text, i) => [String(i), text]))
  const events: WfEvent[] = []
  const emit = (type: string, data: Record<string, unknown>) => {
    events.push({ run_id: RUN_ID, seq: events.length, ts: '2026-12-04T00:00:00+00:00', type, data })
  }
  emit('run_started', { name: RUN_NAME, args: { steps }, script_hash: '', budget_total: null })
  emit('phase_started', { title: 'Review', phase_index: 1 })
  answers.forEach((text, i) => {
    emit('agent_started', { agent_id: `a${i}`, label: `part ${i}`, phase: 'Review', call_index: i, phase_index: 1 })
    emit('agent_finished', { agent_id: `a${i}`, result_summary: text.slice(0, 120), ok: true, error: '' })
  })
  const run: ServedRun = {
    run_id: RUN_ID,
    name: RUN_NAME,
    status,
    error: null,
    author: 'dashboard',
    session_key: 'dashboard:runs',
    event_count: 0,
    source_format: 'python',
    driver,
    capabilities: [],
    result: null,
    source: SCRIPT,
    events,
  }
  if (status === 'finished') {
    emit('log', { message: 'all parts reviewed' })
    emit('run_finished', { result: { answers }, duration_s: 0.5 })
    run.result = { answers }
    run.agent_results = settled
  } else if (status === 'failed') {
    emit('run_failed', { error: 'step failed', where: 'exec' })
    run.error = 'step failed'
    run.partial_results = settled
  } else if (status === 'cancelled') {
    emit('run_cancelled', { reason: 'cancelled' })
    run.error = 'cancelled'
    run.partial_results = settled
  }
  run.event_count = events.length
  return run
}

/** The run list's row for a run: the same record without its payloads. */
function listRow(run: ServedRun): RunSummary {
  const { events: _events, result: _result, source: _source, agent_results: _a, partial_results: _p, ...row } = run
  return row
}

function answer200(body: unknown): Promise<Response> {
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) } as Response)
}

/** The gateway's two run routes, counting the detail reads and the bytes they carry. */
const server = {
  run: null as ServedRun | null,
  otherRun: null as ServedRun | null,
  listFails: false,
  detailFails: false,
  unlisted: false,
  reads: 0,
  planReads: 0,
  cancelPosts: 0,
  bytes: 0,
}

function serve(run: ServedRun, otherRun: ServedRun | null = null) {
  Object.assign(server, {
    run,
    otherRun,
    listFails: false,
    detailFails: false,
    unlisted: false,
    reads: 0,
    planReads: 0,
    cancelPosts: 0,
    bytes: 0,
  })
  vi.stubGlobal(
    'fetch',
    vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/workflows/runs') {
        if (server.listFails) return Promise.resolve({ ok: false, status: 500, json: () => Promise.resolve({}) } as Response)
        const runs: RunSummary[] = []
        if (server.run && !server.unlisted) runs.push(listRow(server.run))
        if (server.otherRun) runs.push(listRow(server.otherRun))
        return answer200({ runs })
      }
      if (url === CANCEL_URL) {
        if (init?.method !== 'POST') throw new Error(`Expected POST ${CANCEL_URL}`)
        server.cancelPosts += 1
        return answer200({ run_id: OTHER_RUN_ID, cancelled: true })
      }
      if (url !== DETAIL_URL && url !== PLAN_URL) throw new Error(`Unexpected request: ${url}`)
      server.reads += 1
      if (url === PLAN_URL) server.planReads += 1
      if (server.detailFails) {
        return Promise.resolve({ ok: false, status: 500, json: () => Promise.resolve({}) } as Response)
      }
      if (!server.run) {
        return Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({ error: 'no such run' }) } as Response)
      }
      const text = JSON.stringify(server.run)
      server.bytes += text.length
      return answer200(JSON.parse(text))
    }),
  )
}

/** Let `ms` of fake time pass in short steps, so React renders between them as a page would. */
async function advance(ms: number) {
  let left = ms
  do {
    const step = Math.min(RENDER_STEP_MS, left)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(step)
    })
    left -= step
  } while (left > 0)
}

/** Render the Runs view and open the run; returns once the read that opens it has landed. */
async function openRun() {
  render(
    <QueryClientProvider client={newQueryClient()}>
      <WorkflowsRuns />
    </QueryClientProvider>,
  )
  await advance(0)
  fireEvent.click(screen.getByText(RUN_NAME))
  await advance(0)
  expect(server.reads).toBe(1)
}

beforeEach(() => {
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe.each([20, 100, 300])('the Runs view with a run of %i steps open', steps => {
  it.each(['finished', 'failed', 'cancelled'] as const)(
    'reads a %s workflow run once in a minute',
    async status => {
      serve(runDetail(steps, status, 'workflow'))
      await openRun()
      await advance(MINUTE_MS)
      expect(
        server.reads,
        `${server.reads} GET ${DETAIL_URL} (${server.bytes} bytes) in 60 s for one open ${status} ` +
          `workflow run of ${steps} steps; it cannot change once it has ended, so the read that opened it answers it`,
      ).toBe(1)
    },
  )

  it('reads a finished workflow run once in graph mode, so its script is parsed once', async () => {
    serve(runDetail(steps, 'finished', 'workflow'))
    await openRun()
    fireEvent.click(screen.getByTestId('workflow-view-graph'))
    await advance(MINUTE_MS)
    expect(
      server.planReads,
      `${server.planReads} GET ${PLAN_URL} in 60 s of graph mode for one finished workflow run of ${steps} ` +
        'steps; each one parses the script on the server, and one answers it',
    ).toBe(1)
  })

  it.each(['running', 'paused'] as const)('keeps polling a %s workflow run every 2 s', async status => {
    serve(runDetail(steps, status, 'workflow'))
    await openRun()
    await advance(MINUTE_MS)
    expect(server.reads).toBe(POLLED_READS)
  })

  it.each(['finished', 'failed'] as const)(
    'keeps polling a %s host run, which its host can retry or re-plan under the same id',
    async status => {
      serve(runDetail(steps, status, 'taskrunner'))
      await openRun()
      await advance(MINUTE_MS)
      expect(server.reads).toBe(POLLED_READS)
    },
  )

  it('shows the 404 of a running run deleted while open, though the list drops it first, then stops reading it', async () => {
    serve(runDetail(steps, 'running', 'workflow'))
    await openRun()
    await advance(10_000)
    server.unlisted = true
    await advance(4_000)
    server.run = null
    await advance(10_000)
    expect(screen.getByText(`GET /runs/${RUN_ID} → 404`)).toBeInTheDocument()
    const readsWhenShown = server.reads
    await advance(MINUTE_MS)
    expect(
      server.reads - readsWhenShown,
      `${server.reads - readsWhenShown} GET ${DETAIL_URL} in the minute after its 404 was shown; ` +
        'a deleted run cannot be read again',
    ).toBe(0)
  })

  it('keeps polling an ended workflow run while the run list cannot be read', async () => {
    serve(runDetail(steps, 'finished', 'workflow'))
    await openRun()
    server.listFails = true
    await advance(MINUTE_MS)
    expect(
      server.reads,
      `${server.reads} GET ${DETAIL_URL} in 60 s with the list failing; the open run is polled every 2 s ` +
        'once the list read (at 2 s) and its one retry (at 3 s) have failed, so the two polls before that are skipped',
    ).toBe(POLLED_READS - 2)
  })

  it('keeps polling a listed ended workflow after a cancel-triggered detail read fails, then stops after recovery', async () => {
    const otherRun = {
      ...runDetail(steps, 'running', 'workflow'),
      run_id: OTHER_RUN_ID,
      name: OTHER_RUN_NAME,
    }
    serve(runDetail(steps, 'finished', 'workflow'), otherRun)
    await openRun()
    server.detailFails = true
    fireEvent.click(screen.getByRole('button', { name: `Cancel ${OTHER_RUN_NAME}` }))
    await advance(2_000)
    expect(server.cancelPosts).toBe(1)
    expect(screen.getByText(OTHER_RUN_NAME)).toBeInTheDocument()
    expect(screen.getByText(`GET /runs/${RUN_ID} → 500`)).toBeInTheDocument()
    expect(server.reads, 'the opening read, the refetch the Cancel forces, and its one retry 1 s later').toBe(3)

    server.detailFails = false
    const readsWhenFailed = server.reads
    await advance(3_000)
    expect(server.reads, 'one 2 s poll after the failed retry, which now succeeds').toBe(readsWhenFailed + 1)
    expect(screen.queryByText(`GET /runs/${RUN_ID} → 500`)).not.toBeInTheDocument()

    const readsWhenRecovered = server.reads
    await advance(MINUTE_MS)
    expect(server.reads).toBe(readsWhenRecovered)
  })

  it('reads an ended workflow run again when its list row reports another checkpoint error', async () => {
    const run = runDetail(steps, 'finished', 'workflow')
    serve({ ...run, error: CHECKPOINT_ERROR, error_code: 'workflow_checkpoint_failed' })
    await openRun()
    expect(screen.getByTestId('workflow-run-tree-error')).toBeInTheDocument()
    server.run = run
    await advance(MINUTE_MS)
    expect(screen.queryByTestId('workflow-run-tree-error')).not.toBeInTheDocument()
    expect(server.reads).toBe(2)
  })
})
