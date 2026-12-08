/**
 * The side panel's Dashboard model reads a sub-agent's id, task, status, stalled
 * flag, last tool, error and spawn-approval state, and a live workflow run's id,
 * name, status, session and error. A frame that moves none of those (a sub-agent's
 * streamed text, a background session's tool row, a workflow log line, a spawn
 * approval being sent) must not rebuild the model or re-render the panel; a change
 * to one of them must, at once.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, waitFor } from '@testing-library/react'
import { Profiler } from 'react'
import { renderWithProviders, createTestStore } from './helpers'
import chatReducer, {
  markSubagentApprovalGone, markSubagentApproving, sseSubagentBatchChunks, sseSubagentPending, sseSubagentSpawn, sseSubagentTool, sseSubagentStalled,
  sseSubagentDone, sseToolActivity, sseToolResult, sseWorkflowEvent,
} from '../store/chatSlice'
import { sseConnected, sseSlots } from '../store/dashboardSlice'
import { api } from '../api/client'
import type { AppDispatch } from '../store'
import type { RunNode } from '../pages/chat/command-center/model'

const calls = vi.hoisted(() => ({ build: 0 }))
vi.mock('../pages/chat/command-center/model', async orig => {
  const actual = await orig<typeof import('../pages/chat/command-center/model')>()
  return { ...actual, buildCommandCenter: (...a: Parameters<typeof actual.buildCommandCenter>) => { calls.build++; return actual.buildCommandCenter(...a) } }
})

import { useCommandCenter } from '../pages/chat/command-center/useCommandCenter'

const FRAMES = 20
const agent = (id: string) => ({ id, task: `task ${id}`, agent: 'kirocrew', status: 'running', streaming: '', lastTool: '', startedAt: 1, toolCount: 0 })

// `root` is the open chat with its own sub-agent; `worker` is a session it created
// (in the panel's scope) with a running sub-agent and one waiting on its spawn
// approval; `other` is a session outside it.
function setup() {
  const slots = ['root', 'worker', 'other'].map(key => ({
    key, title: key, running: false, agent: 'kirocrew', messages: 1, created: '', last_ts: '', tags: [],
    ...(key === 'worker' ? { created_by: 'root' } : {}),
  }))
  const base = chatReducer(undefined, { type: '@@init' })
  const store = createTestStore({
    chat: {
      ...base, activeSlot: 'root', subagents: { open: agent('open') },
      slotActivity: {
        worker: { toolLog: [], subagents: { bg: agent('bg'), ask: { ...agent('ask'), status: 'pending', approval_id: 'ap1' } } },
        other: { toolLog: [], subagents: { far: agent('far') } },
      },
    },
  } as unknown as Parameters<typeof createTestStore>[0])
  store.dispatch(sseConnected())
  store.dispatch(sseSlots(slots as never))
  return store
}

let latest: ReturnType<typeof useCommandCenter>
let commits = 0
function Probe() {
  latest = useCommandCenter('root', true)
  return null
}
const shape = () => JSON.stringify({ nodes: latest.nodes, attention: latest.attention, running: latest.running, blocked: latest.blocked, settled: latest.settled })

beforeEach(() => {
  calls.build = 0
  commits = 0
  vi.spyOn(api, 'pendingQuestions').mockResolvedValue([] as never)
  vi.spyOn(api, 'approvals').mockResolvedValue([])
  vi.spyOn(api, 'workflowRuns').mockResolvedValue({ runs: [] } as never)
  vi.spyOn(api, 'sessionWorkProjection').mockResolvedValue({ value: { items: [] } } as never)
})
afterEach(() => { cleanup(); vi.restoreAllMocks() })

async function mount() {
  const store = setup()
  renderWithProviders(<Profiler id="panel" onRender={() => { commits++ }}><Probe /></Profiler>, { store })
  // Every source read has answered, so the frames below are the only changes.
  await waitFor(() => expect(latest.loading).toBe(false))
  await act(async () => { store.dispatch(sseWorkflowEvent({ run_id: 'wf', session_key: 'root', type: 'run_started', data: { name: 'wf' } })) })
  return store
}

const frames: [string, (d: AppDispatch, f: number) => void][] = [
  ['a sub-agent text frame of the open chat', (d, f) => { d(sseSubagentBatchChunks({ chunks: [{ id: 'open', slot: 'root', text: `t${f}` }] })) }],
  ['a sub-agent text frame of a session in scope', (d, f) => { d(sseSubagentBatchChunks({ chunks: [{ id: 'bg', slot: 'worker', text: `t${f}` }] })) }],
  ['a sub-agent text frame of a session out of scope', (d, f) => { d(sseSubagentBatchChunks({ chunks: [{ id: 'far', slot: 'other', text: `t${f}` }] })) }],
  ['a tool row of a background session', (d, f) => {
    d(sseToolActivity({ slot: 'worker', tool: `tool${f}`, kind: 'other', purpose: '', input_preview: '', tool_call_id: `c${f}` }))
  }],
  ['a tool call and its result in a session out of scope', (d, f) => {
    d(sseToolActivity({ slot: 'other', tool: `tool${f}`, kind: 'other', purpose: '', input_preview: '', tool_call_id: `r${f}` }))
    d(sseToolResult({ slot: 'other', output: `ok ${f}`, tool_call_id: `r${f}`, final: true }))
  }],
  ['a workflow log frame', (d, f) => { d(sseWorkflowEvent({ run_id: 'wf', session_key: 'root', type: 'log', data: { message: `log ${f}` } })) }],
  ['a spawn approval being sent', (d, f) => { d(markSubagentApproving({ id: 'ask', approving: f % 2 === 0 })) }],
]

describe('useCommandCenter: frames that move nothing the model reads', () => {
  it.each(frames)('%s keeps the model and commits nothing', async (_name, frame) => {
    const store = await mount()
    expect(latest.nodes.map(n => n.id)).toEqual(['session:root', 'session:worker', 'subagent:open', 'subagent:bg', 'subagent:ask', 'workflow:wf'])
    const before = shape()
    const c0 = commits
    const b0 = calls.build
    for (let f = 0; f < FRAMES; f++) await act(async () => { frame(store.dispatch, f) })
    expect(shape()).toBe(before)
    expect({ commits: commits - c0, builds: calls.build - b0 }).toEqual({ commits: 0, builds: 0 })
  })
})

describe('useCommandCenter: a change the model reads still lands at once', () => {
  it.each<[string, (d: AppDispatch) => void, (n: RunNode) => boolean]>([
    ['task', d => { d(sseSubagentSpawn({ slot: 'worker', id: 'bg', task: 'a new task', agent: 'kirocrew' })) }, n => n.title === 'a new task'],
    ['last tool', d => { d(sseSubagentTool({ slot: 'root', id: 'open', tool: 'grep' })) }, n => n.detail === 'grep'],
    ['stalled', d => { d(sseSubagentStalled({ slot: 'worker', id: 'bg', stalled: true })) }, n => n.state === 'blocked'],
    ['status', d => { d(sseSubagentDone({ slot: 'root', id: 'open', elapsed: 1 })) }, n => n.state === 'done'],
    ['workflow status', d => { d(sseWorkflowEvent({ run_id: 'wf', session_key: 'root', type: 'run_finished' })) }, n => n.id === 'workflow:wf' && n.state === 'done'],
    ['raised approval', d => { d(sseSubagentPending({ slot: 'root', id: 'new', task: 'asks first', approval_id: 'ap2' })) }, n => n.id === 'subagent:new' && n.state === 'needs_input'],
    ['withdrawn approval', d => { d(markSubagentApprovalGone({ id: 'ask', approval_id: 'ap1' })) }, n => n.id === 'subagent:ask' && n.state === 'waiting'],
  ])('a sub-agent or run %s change rebuilds once', async (_name, change, changed) => {
    const store = await mount()
    const c0 = commits
    const b0 = calls.build
    await act(async () => { change(store.dispatch) })
    expect({ commits: commits - c0, builds: calls.build - b0 }).toEqual({ commits: 1, builds: 1 })
    expect(latest.nodes.some(changed)).toBe(true)
  })
})
