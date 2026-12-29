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
import { resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import type { ChatMessage, ChatSlot } from '../types'

vi.mock('../pages/chat/shared-crew/QueuedSendLabel', () => ({
  QueuedSendLabel: ({ slotKey, admissionWorkId }: { slotKey: string; admissionWorkId?: string }) => (
    <div data-testid="queued-send-stub">{`${slotKey}:${admissionWorkId ?? ''}`}</div>
  ),
}))

const messages = [
  { role: 'user', content: 'waiting send', ts: 't1', meta: { mid: 'm-send', queuedEntryId: 'q-send' } },
  { role: 'user', content: 'requeued steer', ts: 't2', meta: { mid: 'm-steer' } },
] as ChatMessage[]

function ctxFor(i: number): MessageRenderContext {
  return {
    index: i,
    messages,
    running: false,
    key: `k${i}`,
    hideCardOwnedOAuth: false,
    autoDeniedIds: new Set<string>(),
    wrapper: (children) => children,
    row: (children) => children,
  } as MessageRenderContext
}

function Pane({ row, crewmate = true, admissionRows }: { row: number; crewmate?: boolean; admissionRows?: ChatMessage[] }) {
  const { renderers } = useChatPaneRenderers({
    slotKey: 'bot-1',
    busyMode: 'split',
    crewmate: crewmate ? { name: 'atlas' } : undefined,
    crewmateTranscript: undefined,
    messages,
    admissionRows,
    resume: { continuable: false, interrupted: false, continuing: false, onContinue: () => {} },
  })
  const m = messages[row]
  return <>{resolveRenderer(m, renderers)?.render(m, ctxFor(row))}</>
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
