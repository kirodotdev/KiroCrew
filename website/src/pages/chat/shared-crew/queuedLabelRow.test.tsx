import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useRef } from 'react'
import { cleanup, render, renderHook, screen, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { AcceptedWork } from '../../../api/sharedCrew'
import { api } from '../../../api/client'
import { ALL_UNAVAILABLE } from '../../../api/sharedCrewUi'
import type { ChatMessage } from '../../../types'
import { i18nT } from '../../../i18n/t'
import { __resetGatewayConnectedForTests, setGatewayConnected } from '../../../utils/errorReport'
import { QueuedSendLabel } from './QueuedSendLabel'
import { queuedLabelRow, type QueuedLabelAnchor } from './queuedAdmissionRow'
import { useQueuedLabel, type AdmissionFields } from './useQueuedLabel'

vi.mock('../../../hooks/sharedCrew/useOwnerOnlyAction', () => ({ useOwnerOnlyAction: () => false }))

vi.mock('../../../api/client', () => ({
  api: {
    chatSlotStartNow: vi.fn(),
    sharedCrewCancelWork: vi.fn(),
    sharedCrewCapabilities: vi.fn(),
    sharedCrewWork: vi.fn(),
    sharedCrewCapacity: vi.fn(),
    sharedCrewViewer: vi.fn(),
    viewerOwnerOk: vi.fn(),
  },
}))

const waiting: AcceptedWork = {
  work_id: 'w-1', session_key: 's1', operation: 'chat_turn', state: 'queued', revision: 3,
  accepted_at: 1, expires_at: 2, deadline_at: null, reason: 'crew_active_limit',
}

const sent = [
  { role: 'user', content: 'first', ts: 't1' },
  { role: 'assistant', content: 'reply', ts: 't2' },
  { role: 'user', content: 'waiting turn', ts: 't3' },
] as ChatMessage[]

function Rows({ messages, admissionQueued }: { messages: readonly ChatMessage[]; admissionQueued: boolean }) {
  const anchor = useRef<QueuedLabelAnchor | null>(null)
  const next = queuedLabelRow(messages, 'tab-1', admissionQueued, 'w-1', anchor.current, [])
  anchor.current = next.anchor
  return (
    <>
      {messages.map((m, i) => (
        <div key={m.ts} data-testid={`row-${m.ts}`}>
          {i === next.row && <QueuedSendLabel slotKey="tab-1" admissionQueued={admissionQueued} admissionWorkId={next.anchor?.workId} />}
        </div>
      ))}
    </>
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  setGatewayConnected(true)
  vi.mocked(api.sharedCrewCapabilities).mockResolvedValue({ ...ALL_UNAVAILABLE, queueing: 'available' })
  vi.mocked(api.sharedCrewCapacity).mockResolvedValue(null as never)
  vi.mocked(api.sharedCrewViewer).mockResolvedValue(null as never)
  vi.mocked(api.viewerOwnerOk).mockResolvedValue(true)
  vi.mocked(api.sharedCrewWork).mockResolvedValue({ items: [waiting] } as never)
  vi.mocked(api.sharedCrewCancelWork).mockResolvedValue({ ok: false, current: { ...waiting, state: 'admitted', revision: 4 } } as never)
})

afterEach(() => {
  cleanup()
  __resetGatewayConnectedForTests()
})

describe('where the Queued line label is mounted', () => {
  it('stays on its row after the slot leaves admission, until a newer send', () => {
    const queuedNow = queuedLabelRow(sent, 'tab-1', true, 'w-1', null, [])
    expect(queuedNow.row).toBe(2)
    const after = queuedLabelRow(sent, 'tab-1', false, 'w-1', queuedNow.anchor)
    expect(after.row).toBe(2)
    const parked = [...sent, { role: 'user', content: 'parked', ts: 't4', meta: { queuedEntryId: 'q' } }] as ChatMessage[]
    expect(queuedLabelRow(parked, 'tab-1', false, 'w-1', after.anchor).row).toBe(2)
    const newer = [...sent, { role: 'user', content: 'next send', ts: 't4' }] as ChatMessage[]
    expect(queuedLabelRow(newer, 'tab-1', false, 'w-1', after.anchor)).toEqual({ row: -1, anchor: null })
    expect(queuedLabelRow(sent, 'tab-2', false, 'w-1', after.anchor)).toEqual({ row: -1, anchor: null })
  })

  it('keeps the "Not cancelled" notice when Cancel answers 409 and the slot then leaves admission', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const view = (admissionQueued: boolean) => (
      <QueryClientProvider client={qc}><Rows messages={sent} admissionQueued={admissionQueued} /></QueryClientProvider>
    )
    const { rerender } = render(view(true))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('sharedCrew.cancel_work') }, { timeout: 3000 }))
    expect(await screen.findByText(i18nT('sharedCrew.cancel_conflict'))).toBeTruthy()
    rerender(view(false))
    expect(screen.getByTestId('row-t3').textContent).toContain(i18nT('sharedCrew.cancel_conflict'))
  })

  it('keeps the row, with no started state, once the turn it waited on leaves the queue', () => {
    const fields = (queued: boolean): AdmissionFields => ({ queued, workId: 'w-1', queueKey: '', rowMid: '' })
    const { result, rerender } = renderHook(({ f }) => useQueuedLabel(sent, 'tab-1', f), { initialProps: { f: fields(true) } })
    expect(result.current).toEqual({ row: 2, workId: 'w-1' })
    rerender({ f: fields(false) })
    expect(result.current).toEqual({ row: 2, workId: 'w-1' })
  })
})
