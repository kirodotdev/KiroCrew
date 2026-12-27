/**
 * A turn that waits in fair admission keeps the server's `running` flag, but has
 * not started. Every reader that SHOWS a session or a Bot as running reads one
 * derived value (`turnRunning`, or `hasRunningWork` / `onlyWaitsForAdmission`
 * built on it), so a queued Bot with no worker running is never shown running.
 */
import { describe, expect, it } from 'vitest'
import { hasLiveSessionWork, hasRunningWork, onlyWaitsForAdmission, turnRunning } from '../pages/chat/sessionLane'
import { openedSessionRunning } from '../pages/chat/command-center/model'
import { memberState } from '../pages/chat-sidebar/codeChannelCrew'
import { crewAttention } from '../pages/chat-sidebar/CrewGroups'
import type { ChatSlot } from '../types'
import type { Slot } from '../pages/chat-sidebar/types'

const queued = { running: true, admission_queued: true }

describe('a queued turn is in flight, not running', () => {
  it('turnRunning: only a started turn runs', () => {
    expect(turnRunning({ running: true })).toBe(true)
    expect(turnRunning(queued)).toBe(false)
    expect(turnRunning(undefined)).toBe(false)
  })

  it('hasRunningWork: a queued turn alone is not shown as work; it stays live work', () => {
    expect(hasRunningWork(queued)).toBe(false)
    expect(hasLiveSessionWork(queued)).toBe(true)
    expect(hasRunningWork({ ...queued, subagents_running: true })).toBe(true)
    expect(onlyWaitsForAdmission(queued)).toBe(true)
    expect(onlyWaitsForAdmission({ ...queued, subagents_running: true })).toBe(false)
  })

  it('openedSessionRunning: a queued worker does not make its Bot busy', () => {
    const slots = [
      { key: 'root', running: false },
      { key: 'w1', created_by: 'root', ...queued },
    ] as unknown as ChatSlot[]
    expect(openedSessionRunning(slots, 'root')).toBe(false)
    const started = [slots[0], { ...slots[1], admission_queued: false }] as unknown as ChatSlot[]
    expect(openedSessionRunning(started, 'root')).toBe(true)
    const batch = [slots[0], { key: 'w1', created_by: 'root', running: false, subagents_running: true }] as unknown as ChatSlot[]
    expect(openedSessionRunning(batch, 'root')).toBe(true)
  })

  it("memberState: a queued member is not 'working' even in the sidebar's wider running set", () => {
    const sig = { isRunning: () => true, subagentApprovals: () => 0, isUnread: () => false }
    expect(memberState({ key: 'w1', ...queued } as unknown as Slot, sig)).not.toBe('working')
    expect(memberState({ key: 'w1', running: true } as unknown as Slot, sig)).toBe('working')
  })

  it('crewAttention: a queued row does not count as working in the crew header', () => {
    const rows = [{ key: 'w1', ...queued }] as unknown as Slot[]
    expect(crewAttention(rows, undefined, () => true)).toBeNull()
    expect(crewAttention([{ key: 'w1', running: true }] as unknown as Slot[], undefined, () => true)?.kind).toBe('working')
  })
})
