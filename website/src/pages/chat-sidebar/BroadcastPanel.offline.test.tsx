/**
 * In an embedded pane that goes offline, an open Broadcast panel holds Send and
 * keeps the draft: nothing is sent while the link is down.
 */
import { act, fireEvent, render, screen } from '@testing-library/react'
import { Provider } from 'react-redux'
import { describe, expect, it, vi } from 'vitest'
import type { Slot } from './types'
import type { LaneSignals } from './board'

vi.mock('../../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))
const sendTurn = vi.hoisted(() => vi.fn())
vi.mock('../../chat-core/transport/sendTurn', () => ({ sendTurn }))

import BroadcastPanel from './BroadcastPanel'
import { OfflineWatcher } from '../../components/OfflineReading'
import { createTestStore } from '../../test/helpers'
import { sseConnected, sseDisconnected } from '../../store/dashboardSlice'

const slots: Slot[] = [{ key: 'loop-busy', title: 'Babysit', running: true }]
const signals: LaneSignals = {
  subagentStartedCounts: {}, subagentApprovalCounts: {}, workflowActiveSet: new Set(),
  automationRunningSet: new Set(['loop-busy']),
}

describe('BroadcastPanel offline', () => {
  it('holds Send while the pane is offline and keeps the draft', () => {
    const store = createTestStore()
    render(<Provider store={store}><OfflineWatcher /><BroadcastPanel slots={slots} folders={[]} tags={[]} agents={[]} signals={signals} onClose={vi.fn()} onOpenSession={vi.fn()} /></Provider>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    fireEvent.change(screen.getByTestId('broadcast-message'), { target: { value: 'please stop' } })
    const send = screen.getByTestId('broadcast-send')
    expect(send.getAttribute('aria-disabled')).toBe('true')
    fireEvent.click(send)
    expect(sendTurn).not.toHaveBeenCalled()
    expect((screen.getByTestId('broadcast-message') as HTMLTextAreaElement).value).toBe('please stop')
  })
})
