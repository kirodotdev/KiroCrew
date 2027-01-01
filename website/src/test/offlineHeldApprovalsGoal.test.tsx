/**
 * Surfaces an embedded pane keeps on screen while offline: a pending spawn's
 * Approve and Reject are held (Review in panel still opens), and a stopped
 * goal's Clear cannot be pressed.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { OfflineWatcher } from '../components/OfflineReading'
import { SpawnApprovalCard } from '../components/chat-input/SpawnApprovalCard'
import AutoNudgePopover from '../components/AutoNudgePopover'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { __resetForTests } from '../utils/goalDrafts'
import type { AutoNudgeLoop, SubagentActivity } from '../types'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))

beforeEach(() => {
  localStorage.clear()
  __resetForTests()
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve({ ok: true, json: () => Promise.resolve({ loop: null }) })) as unknown as typeof fetch)
})
afterEach(() => { vi.unstubAllGlobals() })

describe('held surfaces offline', () => {
  it('holds a pending spawn decision and keeps Review in panel', () => {
    const resolveOneSpawn = vi.fn(); const resolveSpawnApprovals = vi.fn(); const reviewSpawnApprovals = vi.fn()
    const spawn = { id: 's1', task: 'task s1', agent: '', status: 'pending', streaming: '', lastTool: '', startedAt: 0, elapsed: 0, approval_id: 'spawn:s1' } as unknown as SubagentActivity
    const { store } = renderWithProviders(<><OfflineWatcher />
      <SpawnApprovalCard pendingSpawnApprovals={[spawn]} hasApproval={false} spawnApprovalsResolving={false}
        resolveOneSpawn={resolveOneSpawn} resolveSpawnApprovals={resolveSpawnApprovals} reviewSpawnApprovals={reviewSpawnApprovals} /></>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    const approve = screen.getByRole('button', { name: /^Approve$/ })
    const reject = screen.getByRole('button', { name: /^Reject$/ })
    const review = screen.getByRole('button', { name: /Review in panel/ })
    expect(approve.getAttribute('aria-disabled')).toBe('true')
    expect(reject.getAttribute('aria-disabled')).toBe('true')
    expect(review.hasAttribute('aria-disabled')).toBe(false)
    fireEvent.click(approve); fireEvent.click(reject); fireEvent.click(review)
    expect(resolveOneSpawn).not.toHaveBeenCalled()
    expect(resolveSpawnApprovals).not.toHaveBeenCalled()
    expect(reviewSpawnApprovals).toHaveBeenCalledTimes(1)
  })

  it('disables Clear on a stopped goal while the pane is offline', () => {
    const loop: AutoNudgeLoop = { id: 'l1', slot_key: 'chat-1-100', message: 'goal', idle_secs: 90, max_cycles: 3, cycle_count: 1, active: false, stopped_reason: 'manual', last_fire_ts: 0, next_due_ts: 0 }
    const { store } = renderWithProviders(
      <AutoNudgePopover slotKey="chat-1-100" loop={loop} open onOpenChange={() => {}} onChange={() => {}} onFired={() => {}} />,
    )
    act(() => { store.dispatch(sseConnected()) })
    expect((screen.getByTestId('auto-nudge-clear') as HTMLButtonElement).disabled).toBe(false)
    act(() => { store.dispatch(sseDisconnected()) })
    expect((screen.getByTestId('auto-nudge-clear') as HTMLButtonElement).disabled).toBe(true)
  })
})
