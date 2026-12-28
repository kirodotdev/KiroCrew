import { afterEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({ requestMessageJump: vi.fn() }))
vi.mock('../../lib/pendingMessageJump', () => ({ requestMessageJump: mocks.requestMessageJump }))

import type { AppDispatch, RootState } from '../../store'
import { resumeClosedLink, type LinkJump } from './resumeClosedLink'

/** A dispatch whose resume answers `payload`, and a state whose active chat is `active`. */
function harness(payload: { ok: boolean; key: string }, active: string) {
  const dispatch = vi.fn(() => ({ unwrap: () => Promise.resolve(payload) })) as unknown as AppDispatch
  const getState = () => ({ chat: { activeSlot: active } }) as unknown as RootState
  return { dispatch, getState }
}

/** Lets the resume's already-resolved promise and its handler run (microtasks only). */
const settle = async () => { for (let i = 0; i < 3; i++) await Promise.resolve() }

afterEach(() => { vi.clearAllMocks() })

describe('resumeClosedLink', () => {
  it('files the jump the link named once its chat is resumed and on screen', async () => {
    const { dispatch, getState } = harness({ ok: true, key: 'chat-9-900' }, 'chat-9-900')
    const jump: LinkJump = { sid: 'chat-9-900', ts: '2026-11-01T10:00:05Z', mid: 'm-5' }

    resumeClosedLink(dispatch, getState, { key: 'dashboard_chat-9-900', title: 'Old work' }, jump)
    await settle()

    expect(mocks.requestMessageJump).toHaveBeenCalledWith({ slotKey: 'chat-9-900', ts: '2026-11-01T10:00:05Z', mid: 'm-5' })
  })

  it('files no jump for a chat the captured link did not name', async () => {
    // The page stayed mounted: the capture is from a link to chat-1, the notice resumes chat-9.
    const { dispatch, getState } = harness({ ok: true, key: 'chat-9-900' }, 'chat-9-900')
    const jump: LinkJump = { sid: 'chat-1-100', ts: '2026-11-01T10:00:05Z', mid: 'm-5' }

    resumeClosedLink(dispatch, getState, { key: 'dashboard_chat-9-900', title: 'Old work' }, jump)
    await settle()

    expect(mocks.requestMessageJump).not.toHaveBeenCalled()
  })

  it('keeps the jump when a cron transcript reopens as its job\'s tab', async () => {
    // The closed row is the transcript `cron_0a1b2c3d`; the resume answers its tab `cron-0a1b2c3d`.
    const { dispatch, getState } = harness({ ok: true, key: 'cron-0a1b2c3d' }, 'cron-0a1b2c3d')
    for (const sid of ['cron-0a1b2c3d', 'cron_0a1b2c3d']) {
      resumeClosedLink(dispatch, getState, { key: 'cron_0a1b2c3d', title: 'Nightly' }, { sid, ts: '2026-11-01T10:00:05Z', mid: 'm-5' })
      await settle()
    }

    expect(mocks.requestMessageJump).toHaveBeenCalledTimes(2)
    expect(mocks.requestMessageJump).toHaveBeenCalledWith({ slotKey: 'cron-0a1b2c3d', ts: '2026-11-01T10:00:05Z', mid: 'm-5' })
  })

  it('matches a capture spelled with the dashboard_ prefix', async () => {
    const { dispatch, getState } = harness({ ok: true, key: 'chat-9-900' }, 'chat-9-900')
    const jump: LinkJump = { sid: 'dashboard_chat-9-900', ts: '2026-11-01T10:00:05Z' }

    resumeClosedLink(dispatch, getState, { key: 'dashboard_chat-9-900', title: 'Old work' }, jump)
    await settle()

    expect(mocks.requestMessageJump).toHaveBeenCalledWith({ slotKey: 'chat-9-900', ts: '2026-11-01T10:00:05Z', mid: undefined })
  })
})
