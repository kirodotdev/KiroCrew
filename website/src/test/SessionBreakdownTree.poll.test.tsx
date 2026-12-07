/**
 * Session Breakdown tree polling: a running sub-agent's trace is re-read every
 * 15 s, an ended one stops once a read taken after it ended held a turn (or
 * after 4 reads when none ever arrives). Requests are counted under fake timers.
 */
import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { render, cleanup, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import '../i18n/all'
import { SessionBreakdownTree } from '../pages/SessionBreakdownTree'
import type { ContextTrace } from '../pages/ContextBreakdownPanel'
import type { SubagentActivity } from '../types'

const reads: Record<string, number> = {}
// How many of a key's first reads answer with no rows yet.
const emptyUntil: Record<string, number> = {}
const traceOf = (key: string, hasRows: boolean): ContextTrace => ({
  slot: key,
  turns: hasRows ? [{ phase: 'per_turn', blocks: { history: 6000 }, total_chars: 6000, ordinal: 0 }] : [],
  totals: hasRows ? { history: 6000 } : {},
  injected_chars: hasRows ? 6000 : 0,
  user_chars: 0, peak_context_used: 1000, context_window: 200000, window_days: 14,
})
vi.mock('../api/client', () => ({
  api: {
    telemetryContextTrace: vi.fn((key: string) => {
      reads[key] = (reads[key] ?? 0) + 1
      return Promise.resolve(traceOf(key, reads[key] > (emptyUntil[key] ?? 0)))
    }),
  },
}))

const sub = (id: string, status: SubagentActivity['status']): SubagentActivity => ({
  id, task: 't', agent: 'a', status, streaming: '', lastTool: '', startedAt: 1000, elapsed: 4000,
  childSession: `subagent:${id}`,
})
const mount = (subs: SubagentActivity[]) => {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const tree = (list: SubagentActivity[]) => (
    <QueryClientProvider client={qc}>
      <SessionBreakdownTree subagents={Object.fromEntries(list.map(s => [s.id, s]))} />
    </QueryClientProvider>
  )
  const view = render(tree(subs))
  return (list: SubagentActivity[]) => view.rerender(tree(list))
}
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

beforeEach(() => {
  vi.useFakeTimers()
  for (const k of Object.keys(reads)) delete reads[k]
  for (const k of Object.keys(emptyUntil)) delete emptyUntil[k]
})
afterEach(() => { cleanup(); vi.useRealTimers() })

describe('SessionBreakdownTree trace polling', () => {
  it('re-reads only the running node over ten minutes', async () => {
    mount([sub('a', 'done'), sub('b', 'running'), sub('c', 'stopped'), sub('d', 'error')])
    await advance(10 * 60_000)
    expect(reads['subagent:a']).toBe(1)
    expect(reads['subagent:c']).toBe(1)
    expect(reads['subagent:d']).toBe(1)
    expect(reads['subagent:b']).toBeGreaterThan(40)
  })

  it('keeps re-reading an ended node until a read holds rows, then stops', async () => {
    emptyUntil['subagent:a'] = 2
    mount([sub('a', 'done')])
    await advance(10 * 60_000)
    expect(reads['subagent:a']).toBe(3)
  })

  it('gives up on an ended node that never gets rows after 4 reads', async () => {
    emptyUntil['subagent:a'] = 99
    mount([sub('a', 'done')])
    await advance(10 * 60_000)
    expect(reads['subagent:a']).toBe(4)
  })

  it('reads once more after a running node ends, then stops', async () => {
    const rerender = mount([sub('a', 'running')])
    await advance(65_000)
    const before = reads['subagent:a']
    rerender([sub('a', 'done')])
    await advance(10 * 60_000)
    expect(reads['subagent:a']).toBe(before + 1)
  })
})
