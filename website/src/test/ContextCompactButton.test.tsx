import React from 'react'
import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { act, screen, fireEvent, waitFor } from '@testing-library/react'
import { onlineManager } from '@tanstack/react-query'
import { createTestStore, renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { api } from '../api/client'
import { SlotProvider } from '../providers/SlotContext'
import { endLocalTurn, sseChatMessage, startLocalTurn } from '../store/chatSlice'
import type { RootState } from '../store'

// The context popover's Compact control: one press hands the host its
// `onCompact`, which sends the chat's own `/compact`. The control only saves a
// press whose answer is already known (a response is running, the chat has no
// messages, a backend with no `/compact`); the turn's gate stays the authority.

const SLOT = 'test-slot'
const AUTOCOMPACT = { pct: null, global_pct: 70, agent_pct: null, agent: null, harness_managed: null, manual_compact_unsupported: null, min: 5, max: 90 }
const EXPLAINER = 'Messages stay on screen; the agent keeps only a summary (can\'t be undone)'

// Opening the popover starts the auto-compact read (a React Query on
// `chatSlotAutocompact`), and the Compact control draws only once that read has
// settled. Every wait on it names its own bound: the default one second is too
// short for that chain on a loaded, coverage-instrumented runner.
const QUERY_WAIT = { timeout: 5000 }
const findCompact = (name = 'Compact now') => screen.findByRole('button', { name }, QUERY_WAIT)
/** The control once it takes a press: drawn, which it is only after this
 *  open's own read is in, and not held. */
const findReadyCompact = async () => {
  await waitFor(() => {
    const button = screen.getByRole('button', { name: 'Compact now' })
    expect(button).toBeEnabled()
    expect(button).not.toHaveAttribute('aria-busy')
  }, QUERY_WAIT)
  return screen.getByRole('button', { name: 'Compact now' })
}
const note = () => screen.getByTestId('context-compact-note')

// The context chip lives on the shelf row, which only mounts when the host
// supplies at least one shelf control; onProjectClick is the cheapest.
const base = { onChange: vi.fn(), onSend: vi.fn(), onProjectClick: vi.fn(), contextPct: 62, contextWindowTokens: 200_000, contextUsedTokens: 124_000 }

/** A store whose slots frame counts `messages` rows for the chat under test. */
function storeWithMessages(messages: number) {
  const initial = createTestStore().getState()
  return createTestStore({
    ...initial,
    dashboard: { ...initial.dashboard, slots: [{ key: SLOT, messages, running: false }] } as unknown as RootState['dashboard'],
  })
}

const ui = (props: Partial<React.ComponentProps<typeof ChatInput>> = {}, value = '', slot = SLOT) =>
  <SlotProvider slotId={slot}><ChatInput {...base} value={value} {...props} /></SlotProvider>
const mount = (
  props: Partial<React.ComponentProps<typeof ChatInput>> = {},
  value = '',
  store = storeWithMessages(6),
  queryDefaults: Record<string, unknown> = {},
) => renderWithProviders(ui(props, value), { store, queryDefaults })

const openPopover = () => fireEvent.click(screen.getByLabelText('Context usage'))
const closePopover = async () => {
  fireEvent.keyDown(screen.getByTestId('context-usage-popover'), { key: 'Escape' })
  await waitFor(() => expect(screen.queryByTestId('context-usage-popover')).toBeNull(), QUERY_WAIT)
}

beforeEach(() => {
  base.onChange.mockClear()
  base.onSend.mockClear()
  // Opening the popover on a slot reads its crew log for the cache hit rate.
  vi.spyOn(api, 'sessionCrewLogProjections').mockResolvedValue({ folds: {} } as unknown as Awaited<ReturnType<typeof api.sessionCrewLogProjections>>)
  vi.spyOn(api, 'chatSlotAutocompact').mockResolvedValue(AUTOCOMPACT)
})

describe('context popover: Compact now', () => {
  it('a press compacts once, closes the popover and leaves the draft alone', async () => {
    const onCompact = vi.fn()
    mount({ onCompact }, 'half-written message')
    openPopover()
    const button = await findCompact()
    expect(button).toBeEnabled()
    fireEvent.click(button)
    expect(onCompact).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('context-usage-popover')).toBeNull()
    // The press is the host's send, never the composer's own: the draft stays.
    expect(base.onSend).not.toHaveBeenCalled()
    expect(base.onChange).not.toHaveBeenCalled()
    expect(screen.getByLabelText('Message input')).toHaveValue('half-written message')
  })

  it('says what a press does, on screen and as the button’s description', async () => {
    mount({ onCompact: vi.fn() })
    openPopover()
    const button = await findCompact()
    expect(note()).toHaveTextContent(EXPLAINER)
    expect(button).toHaveAccessibleDescription(EXPLAINER)
  })

  it('draws under the auto-compact section, as the last group of the popover', async () => {
    mount({ onCompact: vi.fn() })
    openPopover()
    const button = await findCompact()
    const autoCompactLabel = await screen.findByText('Auto-compact at', {}, QUERY_WAIT)
    const card = screen.getByTestId('context-usage-popover')
    expect(card.lastElementChild?.contains(button)).toBe(true)
    expect(autoCompactLabel.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  // The chat page's send leaves a mark on its chat until the server confirms
  // the turn (`startLocalTurn`). The control is held by that mark, so these
  // hosts leave it as the page does.
  const hostThatSends = (store: ReturnType<typeof storeWithMessages>) =>
    vi.fn(() => { store.dispatch(startLocalTurn(SLOT)) })

  it('a second press before the chat reports the turn sends nothing more, however long that takes', async () => {
    const store = storeWithMessages(6)
    const onCompact = hostThatSends(store)
    mount({ onCompact }, '', store)
    openPopover()
    const button = await findCompact()
    // The clock is faked from the press on, and a minute passes with no frame
    // from the gateway: a hold that a timer released would have lapsed.
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    fireEvent.click(button)
    expect(onCompact).toHaveBeenCalledTimes(1)
    act(() => { vi.advanceTimersByTime(60_000) })
    vi.useRealTimers()
    openPopover()
    const again = await findCompact()
    expect(again).toBeDisabled()
    expect(note()).toHaveTextContent('Available after the current response')
    fireEvent.click(again)
    expect(onCompact).toHaveBeenCalledTimes(1)
  })

  it('frees when the press was not delivered and the host lifts its mark', async () => {
    const store = storeWithMessages(6)
    const onCompact = hostThatSends(store)
    mount({ onCompact }, '', store)
    openPopover()
    fireEvent.click(await findCompact())
    openPopover()
    expect(await findCompact()).toBeDisabled()
    act(() => { store.dispatch(endLocalTurn(SLOT)) })
    await findReadyCompact()
    expect(note()).toHaveTextContent(EXPLAINER)
  })

  it('hands the hold to the turn the press started, and frees when that turn ends', async () => {
    const store = storeWithMessages(6)
    const onCompact = hostThatSends(store)
    mount({ onCompact }, '', store)
    openPopover()
    fireEvent.click(await findCompact())
    openPopover()
    expect(await findCompact()).toBeDisabled()
    act(() => { store.dispatch(sseChatMessage({ slot: SLOT, role: 'compacting', content: '' })) })
    expect(await findCompact('Compacting…')).toHaveAttribute('aria-busy', 'true')
    act(() => { store.dispatch(sseChatMessage({ slot: SLOT, role: '_done', content: '' })) })
    fireEvent.click(await findReadyCompact())
    expect(onCompact).toHaveBeenCalledTimes(2)
  })

  it('is not offered by a host that passes no compact handler', async () => {
    const { queryClient } = mount()
    openPopover()
    expect(await screen.findByText('Auto-compact at', {}, QUERY_WAIT)).toBeInTheDocument()
    // The control draws behind a read of its own, which can land after the
    // slider's. No such read was ever asked for, so none is on its way.
    expect(queryClient.getQueryState(['slot-manual-compact', SLOT])).toBeUndefined()
    expect(screen.queryByTestId('context-compact-now')).toBeNull()
  })

  it('is not offered on a backend with no manual /compact', async () => {
    vi.spyOn(api, 'chatSlotAutocompact').mockResolvedValue({ ...AUTOCOMPACT, manual_compact_unsupported: 'deepseek' })
    const { queryClient } = mount({ onCompact: vi.fn() })
    openPopover()
    expect(await screen.findByText('Auto-compact at', {}, QUERY_WAIT)).toBeInTheDocument()
    // The control's own answer is in, not only the slider's: it is what leaves the control out.
    await waitFor(() => expect(queryClient.getQueryState(['slot-manual-compact', SLOT])?.status).toBe('success'), QUERY_WAIT)
    expect(screen.queryByTestId('context-compact-now')).toBeNull()
  })

  it('is offered when this open’s read fails, whatever an earlier read of the slider’s said', async () => {
    let answer = () => Promise.resolve({ ...AUTOCOMPACT, manual_compact_unsupported: 'deepseek' as string | null })
    vi.spyOn(api, 'chatSlotAutocompact').mockImplementation(() => answer())
    const onCompact = vi.fn()
    const { queryClient } = mount({ onCompact })
    openPopover()
    await waitFor(() => expect(queryClient.getQueryState(['slot-manual-compact', SLOT])?.status).toBe('success'), QUERY_WAIT)
    expect(screen.queryByTestId('context-compact-now')).toBeNull()
    await closePopover()
    // The chat has moved to a backend that compacts, and this open cannot read
    // it: the slider still holds the old backend's answer, and the control is
    // drawn all the same, for the turn's gate to answer.
    answer = () => Promise.reject(new Error('offline'))
    openPopover()
    fireEvent.click(await findReadyCompact())
    expect(onCompact).toHaveBeenCalledTimes(1)
  })

  it('hands the keyboard focus to the popover when its host stops offering the focused control', async () => {
    const { rerender } = mount({ onCompact: vi.fn() })
    openPopover()
    const button = await findReadyCompact()
    act(() => { button.focus() })
    expect(button).toHaveFocus()
    rerender(ui({}))
    await waitFor(() => expect(screen.queryByTestId('context-compact-now')).toBeNull(), QUERY_WAIT)
    expect(screen.getByTestId('context-usage-popover')).toHaveFocus()
  })

  it('waits for the read that names such a backend, so it never shows and then leaves', async () => {
    let settle: (value: typeof AUTOCOMPACT) => void = () => {}
    vi.spyOn(api, 'chatSlotAutocompact').mockReturnValue(new Promise(resolve => { settle = resolve }))
    mount({ onCompact: vi.fn() })
    openPopover()
    expect(screen.getByText('Remaining')).toBeInTheDocument()
    expect(screen.queryByTestId('context-compact-now')).toBeNull()
    await act(async () => { settle(AUTOCOMPACT) })
    expect(await findCompact()).toBeInTheDocument()
  })

  // The popover makes two reads of the same route: the threshold slider's,
  // which it keeps for 30 seconds, and the Compact control's own, made at every
  // open and kept by none. `answer` is what the route gives next.
  it('asks at every open, and draws nothing a press can reach until that answer is in', async () => {
    let settle: (value: typeof AUTOCOMPACT) => void = () => {}
    let answer = () => Promise.resolve(AUTOCOMPACT)
    const read = vi.spyOn(api, 'chatSlotAutocompact').mockImplementation(() => answer())
    const onCompact = vi.fn()
    mount({ onCompact })
    openPopover()
    await findReadyCompact()
    expect(read).toHaveBeenCalledTimes(2)
    await closePopover()
    // Open again. The chat may be on another agent or harness by now, which
    // the composer cannot see, so the last open's answer is gone: the group's
    // place is held, and there is no control to press, while this open asks.
    answer = () => new Promise(resolve => { settle = resolve })
    openPopover()
    await waitFor(() => expect(read).toHaveBeenCalledTimes(3), QUERY_WAIT)
    expect(screen.getByTestId('context-compact-reading')).toBeInTheDocument()
    expect(screen.queryByTestId('context-compact-now')).toBeNull()
    // This open's answer names a backend with no manual /compact.
    await act(async () => { settle({ ...AUTOCOMPACT, manual_compact_unsupported: 'deepseek' }) })
    await waitFor(() => expect(screen.queryByTestId('context-compact-reading')).toBeNull(), QUERY_WAIT)
    expect(screen.queryByTestId('context-compact-now')).toBeNull()
    expect(onCompact).not.toHaveBeenCalled()
  })

  it('takes a press again once the new answer confirms the backend compacts', async () => {
    const read = vi.spyOn(api, 'chatSlotAutocompact').mockResolvedValue(AUTOCOMPACT)
    const onCompact = vi.fn()
    mount({ onCompact })
    openPopover()
    await findReadyCompact()
    await closePopover()
    openPopover()
    fireEvent.click(await findReadyCompact())
    expect(read).toHaveBeenCalledTimes(3)
    expect(onCompact).toHaveBeenCalledTimes(1)
  })

  it('an open asks for itself, even while the last open’s read is still out', async () => {
    const read = vi.spyOn(api, 'chatSlotAutocompact').mockReturnValue(new Promise(() => {}))
    mount({ onCompact: vi.fn() })
    openPopover()
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2), QUERY_WAIT)
    await closePopover()
    // The control's read is dropped at the close, so this open starts its own.
    openPopover()
    await waitFor(() => expect(read).toHaveBeenCalledTimes(3), QUERY_WAIT)
    expect(screen.queryByTestId('context-compact-now')).toBeNull()
  })

  it('asks even when the browser reports itself offline, so no control stands on no answer', async () => {
    onlineManager.setOnline(false)
    onTestFinished(() => { onlineManager.setOnline(true) })
    const read = vi.spyOn(api, 'chatSlotAutocompact').mockReturnValue(new Promise(() => {}))
    mount({ onCompact: vi.fn() })
    openPopover()
    await waitFor(() => expect(read).toHaveBeenCalled(), QUERY_WAIT)
    expect(screen.getByTestId('context-compact-reading')).toBeInTheDocument()
    expect(screen.queryByTestId('context-compact-now')).toBeNull()
  })

  it('holds no place for the control where the slider’s last read named a backend with no /compact', async () => {
    let answer = () => Promise.resolve({ ...AUTOCOMPACT, manual_compact_unsupported: 'deepseek' as string | null })
    const read = vi.spyOn(api, 'chatSlotAutocompact').mockImplementation(() => answer())
    mount({ onCompact: vi.fn() })
    openPopover()
    expect(await screen.findByText('Auto-compact at', {}, QUERY_WAIT)).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByTestId('context-compact-reading')).toBeNull(), QUERY_WAIT)
    await closePopover()
    answer = () => new Promise(() => {})
    openPopover()
    await waitFor(() => expect(read).toHaveBeenCalledTimes(3), QUERY_WAIT)
    // That popover neither grows for a placeholder nor shrinks when the answer comes.
    expect(screen.queryByTestId('context-compact-reading')).toBeNull()
    expect(screen.queryByTestId('context-compact-now')).toBeNull()
  })

  it('asks again for a chat it returns to', async () => {
    const OTHER = 'other-slot'
    let answer = () => Promise.resolve(AUTOCOMPACT)
    const read = vi.spyOn(api, 'chatSlotAutocompact').mockImplementation(() => answer())
    const onCompact = vi.fn()
    const { rerender } = mount({ onCompact })
    openPopover()
    await findReadyCompact()
    rerender(ui({ onCompact }, '', OTHER))
    await waitFor(() => expect(read).toHaveBeenCalledWith(OTHER, expect.anything()), QUERY_WAIT)
    answer = () => new Promise(() => {})
    const before = read.mock.calls.length
    rerender(ui({ onCompact }))
    await waitFor(() => expect(read.mock.calls.length).toBeGreaterThan(before), QUERY_WAIT)
    expect(read).toHaveBeenLastCalledWith(SLOT, expect.anything())
    expect(screen.queryByTestId('context-compact-now')).toBeNull()
  })

  it('is still offered when that read fails: the turn answers the press', async () => {
    vi.spyOn(api, 'chatSlotAutocompact').mockRejectedValue(new Error('offline'))
    const onCompact = vi.fn()
    mount({ onCompact })
    openPopover()
    expect(await screen.findByText("Couldn't load the auto-compact setting", {}, QUERY_WAIT)).toBeInTheDocument()
    // The control's own read failed too, and a failed read hides nothing.
    fireEvent.click(await findReadyCompact())
    expect(onCompact).toHaveBeenCalledTimes(1)
  })

  it('does not retry the control read when a retryable failure should draw the button', async () => {
    const read = vi.spyOn(api, 'chatSlotAutocompact').mockRejectedValue(
      Object.assign(new Error('throttled'), { status: 429 }),
    )
    const { queryClient } = mount(
      { onCompact: vi.fn() },
      '',
      storeWithMessages(6),
      { retry: 3, retryDelay: 0 },
    )
    openPopover()
    expect(await findReadyCompact()).toBeInTheDocument()
    // The slider keeps the test client's three retries (four attempts). The
    // button's separate query fails once and draws the control immediately.
    await waitFor(() => {
      expect(queryClient.getQueryState(['slot-autocompact', SLOT])?.fetchFailureCount).toBe(4)
      expect(queryClient.getQueryState(['slot-manual-compact', SLOT])?.fetchFailureCount).toBe(1)
      expect(read).toHaveBeenCalledTimes(5)
    }, QUERY_WAIT)
  })

  it('is held while a response runs, and says when it frees', async () => {
    const onCompact = vi.fn()
    const { store } = mount({ onCompact, isRunning: true, onStop: vi.fn() })
    // The chat's own turn is streaming: the first chunk of a reply.
    act(() => { store.dispatch(sseChatMessage({ slot: SLOT, role: 'chunk', content: 'Working on it' })) })
    openPopover()
    const button = await findCompact()
    expect(button).toBeDisabled()
    expect(note()).toHaveTextContent('Available after the current response')
    fireEvent.click(button)
    expect(onCompact).not.toHaveBeenCalled()
    // The turn ends, and the control frees with it.
    act(() => { store.dispatch(sseChatMessage({ slot: SLOT, role: '_done', content: '' })) })
    fireEvent.click(await findReadyCompact())
    expect(onCompact).toHaveBeenCalledTimes(1)
  })

  it('stays ready while only background sub-agents run, though the composer reads busy', async () => {
    const onCompact = vi.fn()
    // The host's composer is busy (`isRunning`) for sub-agents alone: no turn
    // of the chat's own is running, and a person's send starts one beside them.
    mount({ onCompact, isRunning: true, onStop: vi.fn() })
    openPopover()
    const button = await findReadyCompact()
    expect(note()).toHaveTextContent(EXPLAINER)
    fireEvent.click(button)
    expect(onCompact).toHaveBeenCalledTimes(1)
  })

  it('is held while a stop is still landing', async () => {
    mount({ onCompact: vi.fn(), stopState: 'soft_pending', onStop: vi.fn() })
    openPopover()
    expect(await findCompact()).toBeDisabled()
  })

  it('is held in a chat with no messages', async () => {
    const onCompact = vi.fn()
    mount({ onCompact, contextPct: 0, contextUnknown: true, contextUsedTokens: undefined }, '', storeWithMessages(0))
    openPopover()
    const button = await findCompact()
    expect(button).toBeDisabled()
    expect(note()).toHaveTextContent('Nothing to compact yet')
  })

  it('stays ready when a chat with history has no context reading, as after a model switch', async () => {
    const onCompact = vi.fn()
    mount({ onCompact, contextPct: 0, contextUnknown: true, contextUsedTokens: undefined })
    openPopover()
    const button = await findCompact()
    expect(button).toBeEnabled()
    expect(note()).toHaveTextContent(EXPLAINER)
    fireEvent.click(button)
    expect(onCompact).toHaveBeenCalledTimes(1)
  })

  it('stays ready for a chat the slots frame has no row for', async () => {
    mount({ onCompact: vi.fn() }, '', createTestStore())
    openPopover()
    expect(await findCompact()).toBeEnabled()
  })

  it.each([
    ['the gateway is disconnected', { connected: false }],
    ['the composer is locked', { disabled: true }],
    ['the composer is locked for a named reason', { disabled: true, lockedPlaceholder: 'Switching memory mode…' }],
  ])('is held while %s, and gives the composer’s own reason', async (_name, props) => {
    const onCompact = vi.fn()
    mount({ onCompact, ...props })
    openPopover()
    const button = await findCompact()
    expect(button).toBeDisabled()
    // The words the message box itself shows for this state.
    const reason = screen.getByLabelText('Message input').getAttribute('placeholder') ?? ''
    expect(reason).not.toBe('')
    expect(note()).toHaveTextContent(reason)
    expect(button).toHaveAccessibleDescription(reason)
    fireEvent.click(button)
    expect(onCompact).not.toHaveBeenCalled()
  })

  it('is held with no reason of its own where the host locks the composer and says why elsewhere', async () => {
    const onCompact = vi.fn()
    mount({ onCompact, disabled: true, lockedPlaceholder: '' })
    openPopover()
    const button = await findCompact()
    expect(button).toBeDisabled()
    // Not the composer's "Stopping…": nothing is stopping, and the box says nothing.
    expect(screen.getByLabelText('Message input')).toHaveAttribute('placeholder', '')
    expect(note()).toHaveTextContent(EXPLAINER)
    fireEvent.click(button)
    expect(onCompact).not.toHaveBeenCalled()
  })

  it('is held while a collaborator is typing, and names them as the composer does', async () => {
    const onCompact = vi.fn()
    mount({ onCompact, typingLock: { holderName: 'Ana' } })
    openPopover()
    const button = await findCompact()
    expect(button).toBeDisabled()
    expect(note()).toHaveTextContent('Ana is typing…')
    fireEvent.click(button)
    expect(onCompact).not.toHaveBeenCalled()
  })

  it('reads Compacting… while a compaction runs, and swallows a second press', async () => {
    const onCompact = vi.fn()
    const { store } = mount({ onCompact })
    openPopover()
    await findCompact()
    // The frame the gateway sends when a /compact turn (or an automatic
    // compaction) takes the chat.
    act(() => { store.dispatch(sseChatMessage({ slot: SLOT, role: 'compacting', content: '' })) })
    const button = await findCompact('Compacting…')
    // Busy, not disabled: the button the person just pressed keeps its focus.
    expect(button).toHaveAttribute('aria-busy', 'true')
    expect(button).not.toBeDisabled()
    fireEvent.click(button)
    expect(onCompact).not.toHaveBeenCalled()
    expect(screen.getByTestId('context-usage-popover')).toBeInTheDocument()
  })

  it('a running compaction outranks the running-response hold', async () => {
    const { store } = mount({ onCompact: vi.fn(), isRunning: true, onStop: vi.fn() })
    act(() => { store.dispatch(sseChatMessage({ slot: SLOT, role: 'compacting', content: '' })) })
    openPopover()
    await findCompact('Compacting…')
    expect(note()).toHaveTextContent(EXPLAINER)
    await waitFor(() => expect(api.chatSlotAutocompact).toHaveBeenCalled(), QUERY_WAIT)
  })

  it('offers nothing on a peer session, whose gateway compacts it', async () => {
    mount({ onCompact: vi.fn(), sessionOnPeer: true })
    openPopover()
    expect(screen.getByText('Remaining')).toBeInTheDocument()
    expect(screen.queryByTestId('context-compact-now')).toBeNull()
    expect(api.chatSlotAutocompact).not.toHaveBeenCalled()
  })
})
