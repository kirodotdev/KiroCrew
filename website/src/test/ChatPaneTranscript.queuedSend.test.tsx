/**
 * A Bot's chat draws its transcript through `useChatPaneRenderers`. While the
 * slot's turn waits in Shared Crew admission, the queued line and its Start now
 * go on the row the gateway says the turn runs on, as in the Sessions chat.
 */
import { describe, it, expect, vi } from 'vitest'
import { screen } from '@testing-library/react'
import { createTestStore, renderWithProviders } from './helpers'
import dashboardReducer from '../store/dashboardSlice'
import { useChatPaneRenderers } from '../components/ChatPaneTranscript'
import { admissionFields } from '../pages/chat/shared-crew/useQueuedLabel'
import { useAppSelector } from '../store'
import { slotRowByKey } from '../store/slotIndex'
import { resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import type { ChatMessage, ChatSlot } from '../types'

vi.mock('../pages/chat/shared-crew/QueuedSendLabel', () => ({
  QueuedSendLabel: ({ slotKey, admissionWorkId, handOff, ownsCapabilityRead }: { slotKey: string; admissionWorkId?: string; handOff?: boolean; ownsCapabilityRead?: boolean }) => (
    <div data-testid="queued-send-stub" data-hand-off={String(handOff)} data-owns-capabilities={String(ownsCapabilityRead)}>{`${slotKey}:${admissionWorkId ?? ''}`}</div>
  ),
}))

const messages = [
  { role: 'user', content: 'waiting send', ts: 't1', meta: { mid: 'm-send', queuedEntryId: 'q-send' } },
  { role: 'user', content: 'requeued steer', ts: 't2', meta: { mid: 'm-steer' } },
] as ChatMessage[]

function ctxFor(i: number, rows: ChatMessage[] = messages): MessageRenderContext {
  return {
    index: i,
    messages: rows,
    running: false,
    key: `k${i}`,
    hideCardOwnedOAuth: false,
    autoDeniedIds: new Set<string>(),
    wrapper: (children) => children,
    row: (children) => children,
  } as MessageRenderContext
}

function Pane({ row, crewmate = true, admissionRows, rows = messages }: { row: number; crewmate?: boolean; admissionRows?: ChatMessage[]; rows?: ChatMessage[] }) {
  // As ChatPane does: the key comes from the slot row it already reads, a crewmate's pane only.
  const slotRow = useAppSelector((st) => slotRowByKey(st.dashboard.slots, 'bot-1'))
  const { renderers } = useChatPaneRenderers({
    slotKey: 'bot-1',
    busyMode: 'split',
    crewmate: crewmate ? { name: 'atlas' } : undefined,
    crewmateTranscript: undefined,
    messages: rows,
    admissionRows,
    admission: crewmate ? admissionFields(slotRow) : undefined,
    resume: { continuable: false, interrupted: false, continuing: false, onContinue: () => {} },
  })
  const m = rows[row]
  return <>{resolveRenderer(m, renderers)?.render(m, ctxFor(row, rows))}</>
}

function storeWith(slot: Partial<ChatSlot>) {
  const dashboard = dashboardReducer(undefined, { type: '@@test/init' })
  return createTestStore({ dashboard: { ...dashboard, slots: [{ key: 'bot-1', ...slot } as ChatSlot] } })
}

const waiting = { admission_queued: true, admission_work_id: 'w-merged', admission_queue_ids: ['q-send', 'q-steer'], admission_row_mid: 'm-steer' }

describe('a Bot chat puts Start now on the row its waiting turn runs on', () => {
  it('draws the queued line on the requeued steer the gateway names', () => {
    renderWithProviders(<Pane row={1} />, { store: storeWith(waiting) })
    expect(screen.getByTestId('queued-send-stub')).toHaveTextContent('bot-1:w-merged')
  })

  it('keeps the line on the waiting send when a new send is not echoed yet, with no hand-off', () => {
    const rows = [
      { role: 'user', content: 'waiting send', ts: 't1', meta: { mid: 'm-a' } },
      { role: 'user', content: 'just typed', ts: 't2', meta: { optimistic: true, sendId: 's-b' } },
    ] as ChatMessage[]
    const atSend = { admission_queued: true, admission_work_id: 'w-a', admission_queue_ids: [], admission_row_mid: '' }
    renderWithProviders(<><Pane row={0} rows={rows} /><Pane row={1} rows={rows} /></>, { store: storeWith(atSend) })
    const line = screen.getByTestId('queued-send-stub')
    expect(line).toHaveTextContent('bot-1:w-a')
    expect(line).toHaveAttribute('data-hand-off', 'false')
    expect(line).toHaveAttribute('data-owns-capabilities', 'true')
  })

  it('leaves the waiting send it merged after without the line', () => {
    renderWithProviders(<Pane row={0} />, { store: storeWith(waiting) })
    expect(screen.queryByTestId('queued-send-stub')).toBeNull()
  })

  it('draws no line on a send when the turn waits on a notification row the pane hides', () => {
    // The crewmate filter drops the drained `inject` row, so only the full row list has it.
    const full = [...messages, { role: 'inject', content: 'cron note', ts: 't3', meta: { mid: 'm-cron' } }] as ChatMessage[]
    const onCron = { admission_queued: true, admission_work_id: 'w-cron', admission_queue_ids: [], admission_row_mid: 'm-cron' }
    renderWithProviders(<><Pane row={0} admissionRows={full} /><Pane row={1} admissionRows={full} /></>, { store: storeWith(onCron) })
    expect(screen.queryByTestId('queued-send-stub')).toBeNull()
  })

  it('draws no line once the turn has left admission with no earlier anchor', () => {
    renderWithProviders(<Pane row={1} />, { store: storeWith({ ...waiting, admission_queued: false }) })
    expect(screen.queryByTestId('queued-send-stub')).toBeNull()
  })
})
