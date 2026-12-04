/**
 * The computer-use live view reads the slot list only to title the session
 * that sent its last frame. A row write of any other session must not
 * re-render it, and a retitle of the driving session must still reach it.
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { act, screen } from '@testing-library/react'
import { Profiler } from 'react'
import '../i18n/all'
import ComputerUseLiveView from '../components/ComputerUseLiveView'
import { renderWithProviders, createTestStore } from './helpers'
import { sseSlots, sseSlotPatch } from '../store/dashboardSlice'

const rows = (n: number) => Array.from({ length: n }, (_, i) => ({
  key: `chat-${i}`, title: `Session ${i}`, messages: 4, running: false,
  created: '2026-12-04T00:00:00Z', last_ts: '2026-12-04T00:00:00Z',
}))

function pushFrame(sessionKey: string) {
  window.dispatchEvent(new CustomEvent('kirocrew-computer-use-frame', { detail: { data: 'QUJD', format: 'jpeg', session_key: sessionKey } }))
}

describe('computer-use live view and other sessions\' row writes', () => {
  beforeEach(() => {
    // The panel persists its size; one test must not leak it into the next.
    localStorage.clear()
  })

  it.each([
    { n: 20, driver: null },
    { n: 300, driver: null },
    { n: 20, driver: 'chat-3' },
    { n: 300, driver: 'chat-3' },
  ])('$n sessions, driver $driver: 20 row writes of another session re-render no live view', async ({ n, driver }) => {
    const store = createTestStore()
    store.dispatch(sseSlots(rows(n) as never))
    let commits = 0
    renderWithProviders(<Profiler id="live-view" onRender={() => { commits++ }}><ComputerUseLiveView /></Profiler>, { store })
    if (driver) {
      await act(async () => { pushFrame(driver) })
      await screen.findByRole('dialog')
    }
    const settled = commits
    for (let f = 0; f < 20; f++) {
      await act(async () => { store.dispatch(sseSlotPatch({ slots: [{ key: 'chat-1', running: f % 2 === 0, last_message: `m${f}` } as never] })) })
    }
    expect({ sessions: n, driver, liveViewCommitsAfter20RowWrites: commits - settled })
      .toEqual({ sessions: n, driver, liveViewCommitsAfter20RowWrites: 0 })
  })

  it('retitles the driving session when its own row changes', async () => {
    const store = createTestStore()
    store.dispatch(sseSlots(rows(5) as never))
    renderWithProviders(<ComputerUseLiveView />, { store })
    await act(async () => { pushFrame('chat-3') })
    await screen.findByRole('dialog')
    expect(screen.getByText('· Session 3')).toBeInTheDocument()
    await act(async () => { store.dispatch(sseSlotPatch({ slots: [{ key: 'chat-3', title: 'Desktop triage' } as never] })) })
    expect(screen.getByText('· Desktop triage')).toBeInTheDocument()
  })
})
