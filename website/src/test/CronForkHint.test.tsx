/**
 * A cron tab's call refused by the cron job's profile offers a Fork.
 *
 * The pill draws the hint only when its hidden `Refused:` sibling carries the
 * gateway's `fork_offer`. The button runs the chat page's fork-and-open flow
 * (`useForkSession`) on the whole transcript, and the child becomes the active
 * session.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

const mocks = vi.hoisted(() => ({ forkChatSlot: vi.fn(), dashboardConfig: vi.fn() }))
vi.mock('../api/client', async () => {
  const { ApiError } = await import('../api/apiError')
  return {
    SEARCH_MIN_CHARS: 2,
    ApiError,
    api: new Proxy(mocks as Record<string, unknown>, {
      get: (t, p: string) => (p in t ? t[p] : vi.fn().mockResolvedValue([])),
    }),
  }
})

import { store } from '../store'
import type { RootState } from '../store'
import { sseSlots } from '../store/dashboardSlice'
import { setActiveSlot } from '../store/chatSlice'
import { useForkSession } from '../pages/useChatPageSlotSwitches'
import { CronForkHint, CronForkProvider } from '../pages/chat/CronForkHint'
import ToolCallLine from '../pages/chat/ToolCallLine'
import TurnBlock from '../pages/chat/TurnBlock'
import { groupDisplayItems, applyRunningState } from '../pages/chat/groupDisplayItems'
import type { TurnItem } from '../pages/chat/types'
import { renderWithProviders, createTestStore } from './helpers'
import type { ChatMessage, ChatSlot } from '../types'

const SOURCE = 'cron-job-1'
const CHILD = 'chat-fork-child'
const HINT = "This scheduled job's chat has limited permissions. A new chat uses your usual ones."
const REASON = 'Blocked by governance policy: profile denies: fs_write'

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

function refusedCall(refusalMeta: Record<string, unknown>): ChatMessage[] {
  return [
    { role: 'tool', content: 'Tool: fs_write', cls: 'msg msg-tool', meta: { tool_call_id: 'tc_1', done: true } },
    { role: 'tool', content: `Refused: fs_write — ${REASON}`, cls: 'msg msg-tool', meta: { tool_call_id: 'tc_1', ...refusalMeta } },
  ]
}

function chatStore(messages: ChatMessage[]) {
  return createTestStore({
    chat: { messages, toolLog: [], slotRunning: false, activeSlot: SOURCE, mcpApps: {} } as unknown as RootState['chat'],
  })
}

function renderPill(messages: ChatMessage[], pill: ChatMessage = messages[0]) {
  renderWithProviders(
    <CronForkProvider fork={async () => true}>
      <ToolCallLine message={pill} />
    </CronForkProvider>,
    { store: chatStore(messages) },
  )
}

const renderTurnItem = (it: TurnItem): ReactNode => (
  it.kind === 'single'
    ? (it.msg.role === 'tool' ? <ToolCallLine message={it.msg} /> : <div>{it.msg.content}</div>)
    : null
)

function renderSettledTurn(rows: ChatMessage[], fork: () => Promise<boolean> = async () => true) {
  const messages: ChatMessage[] = [
    { role: 'user', content: 'write it', ts: 'u' },
    ...rows,
    { role: 'assistant', content: 'The cron profile refused the write.', ts: 'a' },
  ]
  const turn = applyRunningState(groupDisplayItems(messages), false).find(i => i.kind === 'turn')
  expect(turn).toBeTruthy()
  renderWithProviders(
    <CronForkProvider fork={fork}>
      <TurnBlock turn={turn as never} renderItem={renderTurnItem} collapseAll disclosureKey="t" />
    </CronForkProvider>,
    { store: chatStore(messages) },
  )
}

function renderReusedIdTurns(
  olderMeta: Record<string, unknown>,
  newerMeta: Record<string, unknown>,
  olderPermission?: ChatMessage,
) {
  const [olderCall, olderRefusal] = refusedCall(olderMeta)
  const [newerCall, newerRefusal] = refusedCall(newerMeta)
  const messages: ChatMessage[] = [
    { role: 'user', content: 'first write', ts: 'user-1' },
    { ...olderCall, ts: 'call-1' },
    ...(olderPermission ? [{ ...olderPermission, ts: 'permission-1' }] : []),
    { ...olderRefusal, ts: 'refusal-1' },
    { role: 'assistant', content: 'The first cron write was refused.', ts: 'answer-1' },
    { role: 'user', content: 'second write', ts: 'user-2' },
    { ...newerCall, ts: 'call-2' },
    { ...newerRefusal, ts: 'refusal-2' },
    { role: 'assistant', content: 'The second cron write was refused.', ts: 'answer-2' },
  ]
  const turns = applyRunningState(groupDisplayItems(messages), false).filter(i => i.kind === 'turn')
  expect(turns).toHaveLength(2)
  renderWithProviders(
    <CronForkProvider fork={async () => true}>
      <div data-testid="older-turn">
        <TurnBlock turn={turns[0] as never} renderItem={renderTurnItem} collapseAll disclosureKey="older" />
      </div>
      <div data-testid="newer-turn">
        <TurnBlock turn={turns[1] as never} renderItem={renderTurnItem} collapseAll disclosureKey="newer" />
      </div>
    </CronForkProvider>,
    { store: chatStore(messages) },
  )
  return {
    older: screen.getByTestId('older-turn'),
    newer: screen.getByTestId('newer-turn'),
  }
}

function renderPills(messages: ChatMessage[], pills: ChatMessage[]) {
  renderWithProviders(
    <CronForkProvider fork={async () => true}>
      {pills.map((pill, index) => <ToolCallLine key={index} message={pill} />)}
    </CronForkProvider>,
    { store: chatStore(messages) },
  )
}

function ChatPageFork({ children }: { children: ReactNode }) {
  const { handleFork } = useForkSession({ activeSlot: SOURCE, dispatch: store.dispatch, showActionError: () => {} })
  return <CronForkProvider fork={() => handleFork(undefined, undefined, 'head')}>{children}</CronForkProvider>
}

beforeEach(() => {
  localStorage.clear()
  const slot: ChatSlot = { key: SOURCE, title: SOURCE, messages: 2, running: false, folder_id: '' }
  store.dispatch(sseSlots([slot]))
  store.dispatch(setActiveSlot(SOURCE))
  mocks.dashboardConfig.mockResolvedValue({ tail_fork_enabled: true })
  mocks.forkChatSlot.mockResolvedValue({ ok: true, key: CHILD, title: 'Fork of cron' })
})
afterEach(() => {
  vi.clearAllMocks()
  store.dispatch(setActiveSlot(null))
  store.dispatch(sseSlots([]))
})

describe('CronForkHint', () => {
  it('shows the fixed hint, without the refusal reason, under a refusal outside any step fold', () => {
    renderPill(refusedCall({ fork_offer: 'cron' }))
    expect(screen.getAllByTestId('cron-fork-hint')).toHaveLength(1)
    const hint = screen.getByTestId('cron-fork-hint')
    expect(hint.textContent).toContain(HINT)
    expect(hint.textContent).not.toContain(REASON)
  })

  it('stays out of a refusal without the fork offer', () => {
    renderPill(refusedCall({}))
    expect(screen.queryByTestId('cron-fork-hint')).toBeNull()
  })

  it('forks the whole cron tab from the head and opens the child', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <Provider store={store}>
        <QueryClientProvider client={qc}>
          <ChatPageFork><CronForkHint /></ChatPageFork>
        </QueryClientProvider>
      </Provider>,
    )
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Continue in new chat' })) })

    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(CHILD))
    expect(mocks.forkChatSlot).toHaveBeenCalledWith(SOURCE, undefined, undefined, undefined, 'head')
  })

  it('keeps an older offered refusal with its own pill in folded and expanded views when a later turn reuses the id', () => {
    const { older, newer } = renderReusedIdTurns({ fork_offer: 'cron' }, {})

    expect(within(older).getAllByTestId('cron-fork-hint')).toHaveLength(1)
    expect(within(newer).queryByTestId('cron-fork-hint')).toBeNull()
    const foldedHint = within(older).getByTestId('cron-fork-hint')
    expect(foldedHint.closest('[data-fold-row]')).toBeNull()

    fireEvent.click(within(older).getByRole('button', { name: /worked through/i }))
    expect(within(older).getAllByTestId('cron-fork-hint')).toHaveLength(1)
    expect(within(older).getByTestId('cron-fork-hint').closest('[data-fold-row]')).toBeNull()
    expect(within(newer).queryByTestId('cron-fork-hint')).toBeNull()
  })

  it('keeps a newer offered refusal with its own pill when an older turn reused the id', () => {
    const { older, newer } = renderReusedIdTurns({}, { fork_offer: 'cron' })

    expect(within(older).queryByTestId('cron-fork-hint')).toBeNull()
    expect(within(newer).getAllByTestId('cron-fork-hint')).toHaveLength(1)
    fireEvent.click(within(newer).getByRole('button', { name: /worked through/i }))
    expect(within(older).queryByTestId('cron-fork-hint')).toBeNull()
    expect(within(newer).getAllByTestId('cron-fork-hint')).toHaveLength(1)
    expect(within(newer).getByTestId('cron-fork-hint').closest('[data-fold-row]')).toBeNull()
  })

  it('keeps a later offered profile refusal visible after an earlier permission rejection reused the id', () => {
    const rejectedPermission: ChatMessage = {
      role: 'permission',
      content: 'Approve write?',
      meta: { tool_call_id: 'tc_1', resolved: 'rejected' },
    }
    const { newer } = renderReusedIdTurns({}, { fork_offer: 'cron' }, rejectedPermission)

    expect(within(newer).getAllByTestId('cron-fork-hint')).toHaveLength(1)
    expect(within(newer).getByTestId('cron-fork-hint').closest('[data-fold-row]')).toBeNull()

    fireEvent.click(within(newer).getByRole('button', { name: /worked through/i }))
    expect(within(newer).getAllByTestId('cron-fork-hint')).toHaveLength(1)
    expect(within(newer).getByTestId('cron-fork-hint').closest('[data-fold-row]')).toBeNull()
  })

  it('draws exactly one hint when two pills share an id but only the second has a refusal', () => {
    const [olderCall] = refusedCall({})
    const [newerCall, refusal] = refusedCall({ fork_offer: 'cron' })
    const messages = [olderCall, { ...newerCall }, { ...refusal }]
    renderPills(messages, [messages[0], messages[1]])
    expect(screen.getAllByTestId('cron-fork-hint')).toHaveLength(1)
  })

  it('draws one hint under the toggle, never inside the dimmed fold, folded or open', () => {
    renderSettledTurn(refusedCall({ fork_offer: 'cron' }))
    const toggle = screen.getByRole('button', { name: /worked through/i })
    const underToggle = () => {
      const hints = screen.getAllByTestId('cron-fork-hint')
      expect(hints).toHaveLength(1)
      expect(hints[0].closest('[data-fold-row]')).toBeNull()
      expect(hints[0].parentElement?.previousElementSibling?.contains(toggle)).toBe(true)
    }
    underToggle()
    fireEvent.click(toggle)
    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    underToggle()
  })

  it('keeps the hint busy across an unfold while its fork is still in flight', async () => {
    let finish: (value: boolean) => void = () => {}
    const pending = new Promise<boolean>(resolve => { finish = resolve })
    const fork = vi.fn(() => pending)
    renderSettledTurn(refusedCall({ fork_offer: 'cron' }), fork)

    fireEvent.click(screen.getByRole('button', { name: 'Continue in new chat' }))
    expect(fork).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByRole('button', { name: /worked through/i }))
    const toggleFork = screen.getByRole('button', { name: 'Continue in new chat' })
    expect(toggleFork.getAttribute('aria-busy')).toBe('true')
    expect(toggleFork.getAttribute('aria-disabled')).toBe('true')
    fireEvent.click(toggleFork)
    expect(fork).toHaveBeenCalledTimes(1)

    await act(async () => { finish(true); await pending })
    expect(toggleFork.getAttribute('aria-busy')).toBeNull()
  })

  it('draws no hint under the toggle of a turn whose refusal carries no offer', () => {
    renderSettledTurn(refusedCall({}))
    expect(screen.getByRole('button', { name: /worked through/i })).toBeTruthy()
    expect(screen.queryByTestId('cron-fork-hint')).toBeNull()
  })
})
