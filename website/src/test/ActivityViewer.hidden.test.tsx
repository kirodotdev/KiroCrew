import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import type { SubagentActivity, ToolActivity } from '../types'

// The 30 s liveness re-read of a gone approval, kept by the open activity tab,
// runs only while the document is on screen; a tab shown again reads once at
// once. Counted calls on fake timers, never elapsed time.

vi.mock('../api/client', () => ({
  api: {
    spawnStatus: vi.fn().mockResolvedValue({ result: '' }),
    spawnDelete: vi.fn().mockResolvedValue({}),
    spawnRetry: vi.fn().mockResolvedValue({}),
    spawnList: vi.fn(),
    decideApproval: vi.fn().mockResolvedValue({}),
    artifacts: vi.fn().mockResolvedValue({ artifacts: [] }),
    workflowRuns: vi.fn().mockResolvedValue({ runs: [] }),
  },
}))

vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))

import ActivityViewer from '../pages/chat/ActivityViewer'
import { api } from '../api/client'

const SLOT = 'test-slot'

// A pending spawn whose approval the gateway already refused: the card is
// gone-but-unsettled, so it keeps re-reading the spawn inventory.
const gone: SubagentActivity = {
  id: 'p1',
  task: 'task for p1',
  agent: 'ag-p1',
  status: 'pending',
  streaming: '',
  lastTool: '',
  startedAt: 1_700_000_000_000,
  elapsed: 0,
  approval_id: 'ap-1',
  approvalGone: 'ap-1',
}

function setHidden(hidden: boolean) {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => (hidden ? 'hidden' : 'visible') })
  document.dispatchEvent(new Event('visibilitychange', { bubbles: true }))
}

const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

function mount() {
  return render(
    <Provider store={createTestStore()}>
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <ActivityViewer
            view="subagents"
            subagents={{ p1: gone }}
            toolLog={[] as ToolActivity[]}
            open
            onToggle={vi.fn()}
            slot={SLOT}
          />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

describe('ActivityViewer gone-approval liveness read in a hidden tab', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    // A failed read leaves the card gone, so the re-read keeps going.
    vi.mocked(api.spawnList).mockRejectedValue(new Error('offline'))
    setHidden(false)
  })
  afterEach(() => {
    vi.useRealTimers()
    setHidden(false)
  })

  it('reads no inventory while the document is hidden', async () => {
    const view = mount()
    setHidden(true)
    await advance(3 * 30_000)
    expect(api.spawnList).not.toHaveBeenCalled()
    view.unmount()
  })

  it('reads once at once when the hidden document is shown, then every 30 s', async () => {
    const view = mount()
    setHidden(true)
    await advance(3 * 30_000)
    setHidden(false)
    await advance(0)
    expect(api.spawnList).toHaveBeenCalledTimes(1)
    await advance(2 * 30_000)
    expect(api.spawnList).toHaveBeenCalledTimes(3)
    view.unmount()
  })

  it('still reads every 30 s while the document is shown', async () => {
    const view = mount()
    await advance(3 * 30_000)
    expect(api.spawnList).toHaveBeenCalledTimes(3)
    view.unmount()
  })

  it('reads nothing after the card unmounts', async () => {
    const view = mount()
    view.unmount()
    await advance(3 * 30_000)
    expect(api.spawnList).not.toHaveBeenCalled()
  })
})
