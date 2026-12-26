/**
 * The desktop agent panel's sends (`/desktop-agent`): the send order, that a
 * send asks for a run only once the shell took the panel's live report, and
 * every send receipt's ruling. The fakes and helpers are
 * `src/test/desktopAgentPageSetup.tsx`'s; the rest of the panel is
 * `DesktopAgentPage.test.tsx`'s.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { bridge, calls, echoSteer, endDesktopAgentPageCase, enter, field, fx, installBridge, mount, openIsland, ready, reply, resetDesktopAgentPageCase, runningStore, sendDispatched, sendFailed, shortcut, SLOT, state, tool, type, userRow, viewIs } from '../../test/desktopAgentPageSetup'
import type { DesktopAgentState } from '../../api/client/browserAndComputerUse'
import { api, ApiError } from '../../api/client'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import { appendSlotMessage, confirmOptimisticSend, setQuestionCard, syncSlotRunningFromServer } from '../../store/chatSlice'
import { i18nT } from '../../i18n/t'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import DesktopAgentPage from './DesktopAgentPage'
import { silencesRepliesOf, speaksRepliesBySentence, speaksRepliesOf, speaksRepliesWithFallback } from '../../lib/autoSpeakSlots'
import { INPUT_MODE_STORAGE_KEY, LIVE_ACK_TIMEOUT_MS, SUMMON_WAIT_TIMEOUT_MS } from './useDesktopAgentPanel'

beforeEach(() => {
  resetDesktopAgentPageCase()
  // The send's answer, which tests here change, starts dispatched in each.
  fx.sendTurn.mockReset().mockImplementation(sendDispatched)
})

afterEach(() => {
  endDesktopAgentPageCase()
})

describe('desktop agent panel: sending', () => {
  it('summons on the shortcut, then asks, then sends the text in the desktop chat', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    const view = mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(api.summonDesktopAgent).toHaveBeenCalledTimes(1))
    expect(document.activeElement).toBe(field())

    type('press 3 in Calculator')
    enter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(calls).toEqual(['summon', 'ask', 'sendTurn'])
    // One id names the ask and the message that answers it.
    expect(api.askDesktopAgent).toHaveBeenCalledWith(false, 'send-1')
    expect(fx.sendTurn).toHaveBeenCalledWith(expect.objectContaining({ message: 'press 3 in Calculator', slot: SLOT, meta: { sendId: 'send-1' } }))
    expect(fx.disarmForSend).toHaveBeenCalled()
    await waitFor(() => expect(userRow(view.store)?.meta?.optimistic).toBeUndefined())
    await openIsland()
    expect(field().value).toBe('')
  })

  it('while a send is on its way, Stop is the first control, in the slot beside the words on their way, and it stops', async () => {
    let answerAsk: (value: { ok: true; slot: string; session_key: string }) => void = () => {}
    vi.spyOn(api, 'askDesktopAgent').mockImplementation(() => new Promise(resolve => { calls.push('ask'); answerAsk = resolve }))
    // Each face draws a box and the surface its own style's size; the shell
    // takes every size at once.
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      const size = this.hasAttribute('data-desktop-agent-surface')
        ? { width: Number.parseFloat(this.style.width) || 0, height: Number.parseFloat(this.style.height) || 0 }
        : this.dataset.desktopAgentFace !== undefined ? { width: 272, height: 36 } : { width: 0, height: 0 }
      return { ...size, x: 0, y: 0, top: 0, left: 0, right: size.width, bottom: size.height, toJSON: () => ({}) } as DOMRect
    })
    bridge.setPanelSize = vi.fn(async () => true)
    mount(state('idle'))
    await ready()
    type('press 3 in Calculator')
    enter()
    await viewIs('mark')
    const stop = screen.getByTestId('desktop-agent-stop')
    await waitFor(() => expect(stop).toBeVisible())
    expect(stop).toHaveAccessibleName('Stop')
    expect(screen.getAllByRole('button')[0]).toBe(stop)
    expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-ring', 'sending')
    expect(screen.getByTestId('desktop-agent-chip-word')).toHaveTextContent('press 3 in Calculator')
    fireEvent.click(stop)
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    await act(async () => { answerAsk({ ok: true, slot: SLOT, session_key: 'session-1' }) })
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })

  it('shows a busy refusal on the pill and sends nothing', async () => {
    vi.spyOn(api, 'askDesktopAgent').mockResolvedValue({ ok: false, error: 'desktop_agent_busy' })
    mount(state('idle'))
    await ready()
    type('again')
    enter()
    expect(await screen.findByText('Still working on the last request')).toBeInTheDocument()
    await viewIs('pill')
    expect(fx.sendTurn).not.toHaveBeenCalled()
    expect(field().value).toBe('again')
    // The error line widens the pill up to the panel's widest before it wraps.
    const notes = screen.getByTestId('desktop-agent-notes')
    expect(notes).toContainElement(screen.getByTestId('desktop-agent-error'))
    expect(notes).toHaveClass('w-max', 'min-w-68', 'max-w-full')
  })

  it('words that pass the narrow field once Send shares its row take the wide face, given back by a refused send included', async () => {
    vi.spyOn(api, 'askDesktopAgent').mockResolvedValue({ ok: false, error: 'desktop_agent_busy' })
    // The field lays out 7 px a letter, and is 180 px wide alone in its row,
    // 130 px once Send shares it: 19 letters fit only while Send is away.
    const proto = HTMLInputElement.prototype as unknown as Record<string, unknown>
    Object.defineProperty(proto, 'scrollWidth', { configurable: true, get(this: HTMLInputElement) { return this.value.length * 7 } })
    Object.defineProperty(proto, 'clientWidth', { configurable: true, get(this: HTMLInputElement) { return screen.queryByTestId('desktop-agent-send') ? 130 : 180 } })
    try {
      mount(state('idle'))
      await ready()
      expect(screen.getByTestId('desktop-agent-field-row')).toHaveAttribute('data-wide', 'false')
      type('Add milk to my list')
      expect(screen.getByTestId('desktop-agent-field-row')).toHaveAttribute('data-wide', 'true')
      enter()
      expect(await screen.findByText('Still working on the last request')).toBeInTheDocument()
      expect(field().value).toBe('Add milk to my list')
      expect(screen.getByTestId('desktop-agent-field-row')).toHaveAttribute('data-wide', 'true')
    } finally {
      delete proto.scrollWidth
      delete proto.clientWidth
    }
  })

  it('a Stop while ask is out sends nothing, keeps the words and is the one stop request', async () => {
    let answerAsk: (value: { ok: true; slot: string; session_key: string }) => void = () => {}
    vi.spyOn(api, 'askDesktopAgent').mockImplementation(() => new Promise(resolve => { calls.push('ask'); answerAsk = resolve }))
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    mount(state('idle'))
    await ready()
    type('press 3 in Calculator')
    enter()
    await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledTimes(1))
    // Stop is on screen while the send waits, and the shortcut means stop.
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
    await act(async () => { shortcut() })
    expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1)

    await act(async () => { answerAsk({ ok: true, slot: SLOT, session_key: 'session-1' }) })
    await viewIs('pill')
    expect(fx.sendTurn).not.toHaveBeenCalled()
    expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1)
    expect(calls).toEqual(['summon', 'ask', 'stop'])
    expect(field().value).toBe('press 3 in Calculator')
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Stopped')
  })

  it('an ask the gateway refused because the Stop got there first shows no error', async () => {
    let answerAsk: (value: { ok: false; error: string }) => void = () => {}
    vi.spyOn(api, 'askDesktopAgent').mockImplementation(() => new Promise(resolve => { calls.push('ask'); answerAsk = resolve }))
    mount(state('idle'))
    await ready()
    type('open Notes')
    enter()
    await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    await act(async () => { answerAsk({ ok: false, error: 'desktop_agent_stopped' }) })
    await viewIs('pill')
    expect(screen.queryByTestId('desktop-agent-error')).toBeNull()
    expect(fx.sendTurn).not.toHaveBeenCalled()
    expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1)
    expect(field().value).toBe('open Notes')
  })

  it('asks only once the shell has taken the panel\'s live report', async () => {
    const answers: ((took: boolean) => void)[] = []
    installBridge('granted', report => (report.live
      ? new Promise<boolean>(resolve => { calls.push('live'); answers.push(resolve) })
      : Promise.resolve(true)))
    mount(state('idle'))
    await ready()
    type('press 3 in Calculator')
    enter()
    await waitFor(() => expect(calls).toContain('live'))
    expect(bridge.reportState).toHaveBeenCalledWith(expect.objectContaining({ live: true, listening: false }))
    expect(api.askDesktopAgent).not.toHaveBeenCalled()
    // Stop is on screen while the send waits for the shell.
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
    await act(async () => { answers.forEach(answer => answer(true)) })
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(calls.indexOf('live')).toBeLessThan(calls.indexOf('ask'))
    expect(calls.filter(call => call !== 'live')).toEqual(['summon', 'ask', 'sendTurn'])
  })

  it.each([
    ['refused', async () => false],
    ['answered with anything but true', async () => undefined as unknown as boolean],
    ['rejected', () => Promise.reject(new Error('no handler'))],
  ])('a live report the shell %s sends nothing: the words stay with the send error', async (_how, answerLive) => {
    installBridge('granted', report => (report.live ? answerLive() : Promise.resolve(true)))
    mount(state('idle'))
    await ready()
    type('press 3 in Calculator')
    enter()
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    expect(api.askDesktopAgent).not.toHaveBeenCalled()
    expect(fx.sendTurn).not.toHaveBeenCalled()
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    expect(field().value).toBe('press 3 in Calculator')
    await viewIs('pill')
    // The panel's own state is the last the shell hears.
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false })))
  })

  it('a live report the shell does not answer in time sends nothing: the words stay with the send error', async () => {
    installBridge('granted', report => (report.live ? new Promise<boolean>(() => {}) : Promise.resolve(true)))
    mount(state('idle'))
    await ready()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      type('press 3 in Calculator')
      enter()
      expect(bridge.reportState).toHaveBeenCalledWith(expect.objectContaining({ live: true, listening: false }))
      await act(async () => { await vi.advanceTimersByTimeAsync(LIVE_ACK_TIMEOUT_MS - 1) })
      expect(screen.queryByText(sendFailed())).toBeNull()
      await act(async () => { await vi.advanceTimersByTimeAsync(1) })
      expect(screen.getByText(sendFailed())).toBeInTheDocument()
      expect(api.askDesktopAgent).not.toHaveBeenCalled()
      expect(fx.sendTurn).not.toHaveBeenCalled()
      expect(field().value).toBe('press 3 in Calculator')
    } finally {
      vi.useRealTimers()
    }
  })

  it('a click on a question\'s answer goes to the agent: its ask names no message', async () => {
    const view = mount(state('idle'))
    await ready()
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, questions: [{ question: 'Which note?', options: [{ label: 'Groceries' }, { label: 'Work' }] }] })) })
    await viewIs('island')
    fireEvent.click(screen.getByText('Work'))
    fireEvent.click(screen.getByText('Submit'))
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(api.askDesktopAgent).toHaveBeenCalledWith(false, undefined)
  })

  it('a question\'s answer the shell would not take live comes back into the field, unsent', async () => {
    installBridge('granted', async report => !report.live)
    const view = mount(state('idle'))
    await ready()
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, questions: [{ question: 'Which note?', options: [{ label: 'Groceries' }, { label: 'Work' }] }] })) })
    await viewIs('island')
    fireEvent.click(screen.getByText('Work'))
    fireEvent.click(screen.getByText('Submit'))
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    expect(api.askDesktopAgent).not.toHaveBeenCalled()
    expect(field().value).toBe('Work')
  })

  it('a Stop while the shell has the live report asks for nothing, keeps the words and is the one stop request', async () => {
    const answers: ((took: boolean) => void)[] = []
    installBridge('granted', report => (report.live
      ? new Promise<boolean>(resolve => { answers.push(resolve) })
      : Promise.resolve(true)))
    mount(state('idle'))
    await ready()
    type('press 3 in Calculator')
    enter()
    await waitFor(() => expect(answers.length).toBeGreaterThan(0))
    // The shortcut reached the panel before the shell took the report: it is the panel's stop.
    await act(async () => { shortcut() })
    expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1)
    await act(async () => { answers.forEach(answer => answer(true)) })
    await viewIs('pill')
    expect(api.askDesktopAgent).not.toHaveBeenCalled()
    expect(fx.sendTurn).not.toHaveBeenCalled()
    expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1)
    expect(field().value).toBe('press 3 in Calculator')
    expect(screen.queryByText(sendFailed())).toBeNull()
  })

  it('a follow-up opened while its send is out shows none of the run\'s before; its own rows show as they come', async () => {
    const view = mount(state('running'), runningStore())
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'user', content: 'open Notes', cls: 'msg msg-u' } }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('The list is open.') }))
    })
    await openIsland()
    expect(screen.getByTestId('desktop-agent-step')).toBeInTheDocument()
    act(() => {
      view.store.dispatch(syncSlotRunningFromServer({ slot: SLOT, running: false, stopping: false }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle', { run: { state: 'idle', reason: 'done', target_app: '' } }))
    })
    expect(await screen.findByTestId('desktop-agent-reply')).toHaveTextContent('The list is open.')
    vi.spyOn(api, 'askDesktopAgent').mockImplementation(() => new Promise(() => {}))
    type('now open Mail')
    enter()
    await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalled())
    if (!screen.queryByTestId('desktop-agent-island')) await openIsland()
    expect(screen.getByTestId('desktop-agent-now')).toBeInTheDocument()
    expect(screen.queryByTestId('desktop-agent-step')).toBeNull()
    expect(screen.queryByTestId('desktop-agent-reply')).toBeNull()
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'user', content: 'now open Mail', cls: 'msg msg-u' } })) })
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-2') })) })
    await waitFor(() => expect(screen.getAllByTestId('desktop-agent-step')).toHaveLength(1))
  })

  /** A failed State read is read again at once, not after React Query's backoff. */
  const NO_RETRY_WAIT = { retryDelay: 0 }

  // No State to update: the panel keeps the chat `ask` readied and the run it
  // set going, so the rows show and the run has its Stop, here and in the shell.
  // A read that failed shows its error, and an error during a run opens the
  // island by itself; one still out leaves the mark, which opens it.
  it.each([
    ['still out', () => new Promise<DesktopAgentState>(() => {}), async () => {}, 'mark', openIsland],
    ['failed', () => Promise.reject(new Error('down')), () => screen.findByTestId('desktop-agent-state-error'), 'island', async () => {}],
  ])('a send while the first State read is %s keeps the run stoppable', async (_how, read, readSettled, face, open) => {
    vi.spyOn(api, 'getDesktopAgentState').mockImplementation(read)
    const view = renderWithProviders(<DesktopAgentPage />, { route: '/desktop-agent', queryDefaults: NO_RETRY_WAIT })
    await readSettled()
    type('press 3 in Calculator')
    enter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    await viewIs(face)
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: true, listening: false })))
    await open()
    expect(screen.getByTestId('desktop-agent-now')).toHaveTextContent('Working')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') })) })
    // The step shows in the list; the head row keeps the status words.
    await waitFor(() => expect(screen.getByTestId('desktop-agent-step')).toHaveTextContent('Click in Notes'))
    expect(screen.getByTestId('desktop-agent-now')).toHaveTextContent('Working')
    // The shortcut during the run is its Stop, and the State it answers with
    // takes over.
    await act(async () => { shortcut() })
    expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-stop')).toBeNull())
    expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false }))
  })

  it('a late send no turn took, with no State read yet, releases the run `ask` set going', async () => {
    vi.spyOn(api, 'getDesktopAgentState').mockRejectedValue(new Error('down'))
    vi.spyOn(api, 'chatSlots').mockResolvedValue([{ key: SLOT, running: false }] as never)
    fx.sendTurn.mockImplementation(async () => { calls.push('sendTurn'); return { status: 'response-late', body: {} } })
    renderWithProviders(<DesktopAgentPage />, { route: '/desktop-agent', queryDefaults: NO_RETRY_WAIT })
    type('scroll down')
    enter()
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    expect(calls).toEqual(['summon', 'ask', 'sendTurn', 'stop'])
  })

  it('the first State that arrives after such a send is the one the panel shows', async () => {
    vi.spyOn(api, 'getDesktopAgentState').mockImplementation(() => new Promise<DesktopAgentState>(() => {}))
    const view = renderWithProviders(<DesktopAgentPage />, { route: '/desktop-agent' })
    type('press 3 in Calculator')
    enter()
    await viewIs('mark')
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle', { run: { state: 'idle', reason: 'done', target_app: '' } })) })
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-stop')).toBeNull())
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
  })

  it('the field steers into the run\'s turn while it runs, so the person can guide it', async () => {
    mount(state('running'), runningStore())
    await viewIs('mark')
    await openIsland()
    type('use the second window')
    enter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledWith({ slot: SLOT, message: 'use the second window', steer: true, meta: { sendId: expect.any(String) } }))
    expect(api.askDesktopAgent).not.toHaveBeenCalled()
    expect(field().value).toBe('')
  })

  it('with Speak replies on, the chat is read aloud as its reply streams, by the webview when the gateway cannot', async () => {
    const view = mount(state('idle', { speak_replies: true }))
    await ready()
    await waitFor(() => expect(speaksRepliesOf(SLOT)).toBe(true))
    expect(speaksRepliesWithFallback(SLOT)).toBe(true)
    // The hands-free echo rule reads what plays by the sentence.
    expect(speaksRepliesBySentence(SLOT)).toBe(true)
    act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle', { speak_replies: false }))
    })
    await waitFor(() => expect(speaksRepliesOf(SLOT)).toBe(false))
    // What it was reading, and the sentences waiting behind it, end with the switch.
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
  })

  it('with Speak replies off, the chat is not read aloud', async () => {
    mount(state('idle'))
    await ready()
    expect(speaksRepliesOf(SLOT)).toBe(false)
    // Nor by the dashboard's own auto-speak.
    await waitFor(() => expect(silencesRepliesOf(SLOT)).toBe(true))
  })

  it('the shortcut ends a reading in typing mode too', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    mount(state('idle', { speak_replies: true }))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(fx.stopSpeaking).toHaveBeenCalledTimes(1))
    expect(document.activeElement).toBe(field())
  })

  it('switching to voice ends a reading, even before macOS lets the panel listen', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    installBridge('not-determined')
    mount(state('idle', { speak_replies: true }))
    await ready()
    fireEvent.click(screen.getByTestId('desktop-agent-mode'))
    await waitFor(() => expect(fx.stopSpeaking).toHaveBeenCalledTimes(1))
    expect(fx.startVoice).not.toHaveBeenCalled()
  })

  it('Stop ends a reading', async () => {
    mount(state('running', { speak_replies: true }))
    // Still on after the Stop, so only the Stop itself can end the reading.
    vi.spyOn(api, 'stopDesktopAgent').mockResolvedValue(state('stopped', { speak_replies: true }))
    await viewIs('mark')
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
  })
})

describe('desktop agent panel: each send receipt', () => {
  /** Sends *words* from the pill with *receipt* as sendTurn's answer. */
  async function sendWith(receipt: Record<string, unknown>, words = 'scroll down', store?: ReturnType<typeof createTestStore>) {
    fx.sendTurn.mockImplementation(async () => { calls.push('sendTurn'); return { body: {}, ...receipt } })
    const view = mount(state('idle'), store)
    await ready()
    type(words)
    enter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    return view
  }
  const unconfirmedLine = () => screen.queryByTestId('desktop-agent-unconfirmed')

  it('dispatched: the row is the server\'s and the field stays empty', async () => {
    const view = await sendWith({ status: 'dispatched' })
    await waitFor(() => expect(userRow(view.store)?.meta?.optimistic).toBeUndefined())
    expect(userRow(view.store)?.content).toBe('scroll down')
    await viewIs('mark')
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    expect(screen.queryByTestId('desktop-agent-error')).toBeNull()
  })

  it('queued: the row goes, the chat\'s queue holds the words', async () => {
    const view = await sendWith({ status: 'queued' })
    await waitFor(() => expect(userRow(view.store)).toBeUndefined())
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    expect(screen.queryByTestId('desktop-agent-error')).toBeNull()
  })

  it('unknown: nothing is undone and nothing comes back', async () => {
    const view = await sendWith({ status: 'unknown' })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-panel')).toHaveAttribute('data-view', 'mark'))
    expect(userRow(view.store)?.meta?.optimistic).toBe(true)
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    await openIsland()
    expect(field().value).toBe('')
    expect(screen.queryByTestId('desktop-agent-error')).toBeNull()
  })

  it.each([
    ['refused', { status: 'refused', reason: 'Session is gone' }, () => 'Session is gone'],
    ['transport-error', { status: 'transport-error' }, sendFailed],
  ])('%s: the words come back, the run is released with one stop', async (_name, receipt, message) => {
    const view = await sendWith(receipt)
    expect(await screen.findByText(message())).toBeInTheDocument()
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    expect(userRow(view.store)).toBeUndefined()
    await viewIs('pill')
    expect(field().value).toBe('scroll down')
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
  })

  it('a send refused after a Stop sends no second stop', async () => {
    let answerSend: (value: { status: 'refused'; body: object; reason: string }) => void = () => {}
    fx.sendTurn.mockImplementation(() => new Promise(resolve => { calls.push('sendTurn'); answerSend = resolve }))
    mount(state('idle'))
    await ready()
    type('scroll down')
    enter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    await act(async () => { answerSend({ status: 'refused', body: {}, reason: 'Session is gone' }) })
    expect(await screen.findByText('Session is gone')).toBeInTheDocument()
    expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1)
    expect(calls).toEqual(['summon', 'ask', 'sendTurn', 'stop'])
  })

  it('response-late before the POST left (a Stop cancelled it): the words come back, and that Stop is the only one', async () => {
    const slots = vi.spyOn(api, 'chatSlots')
    let answerSend: (value: Record<string, unknown>) => void = () => {}
    fx.sendTurn.mockImplementation(() => new Promise(resolve => { calls.push('sendTurn'); answerSend = resolve }))
    const view = mount(state('idle'))
    await ready()
    type('scroll down')
    enter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    await act(async () => { answerSend({ status: 'response-late', unsent: true, body: {} }) })
    await waitFor(() => expect(userRow(view.store)).toBeUndefined())
    await viewIs('pill')
    expect(field().value).toBe('scroll down')
    expect(unconfirmedLine()).toBeNull()
    expect(screen.queryByTestId('desktop-agent-error')).toBeNull()
    expect(slots).not.toHaveBeenCalled()
    expect(calls).toEqual(['summon', 'ask', 'sendTurn', 'stop'])
  })

  it('response-late, then a turn the slot list shows running: the run keeps going and the words leave again', async () => {
    let answerSlots: (rows: unknown) => void = () => {}
    vi.spyOn(api, 'chatSlots').mockImplementation(() => new Promise(resolve => { answerSlots = resolve }) as never)
    fx.sendTurn.mockImplementation(async () => { calls.push('sendTurn'); return { status: 'response-late', body: {} } })
    const view = mount(state('idle'))
    await ready()
    // The gateway runs the turn `ask` set going.
    vi.spyOn(api, 'getDesktopAgentState').mockResolvedValue(state('running'))
    type('scroll down')
    enter()
    // While the panel reads, the words are back and the line says so; the
    // island opens to show them.
    expect(await screen.findByTestId('desktop-agent-unconfirmed')).toHaveTextContent(i18nT('pages.chatSidebar.needsMeCard.unconfirmed'))
    await viewIs('island')
    expect(field().value).toBe('scroll down')
    await act(async () => { answerSlots([{ key: 'other', running: false }, { key: SLOT, running: true }]) })
    await waitFor(() => expect(unconfirmedLine()).toBeNull())
    expect(field().value).toBe('')
    expect(userRow(view.store)?.meta?.optimistic).toBeUndefined()
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    expect(screen.queryByTestId('desktop-agent-error')).toBeNull()
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
  })

  it('response-late after the server echoed the row: admitted without reading the slot list', async () => {
    const slots = vi.spyOn(api, 'chatSlots')
    let echo: () => void = () => {}
    fx.sendTurn.mockImplementation(async () => {
      calls.push('sendTurn')
      echo()
      return { status: 'response-late', body: {} }
    })
    const view = mount(state('idle'))
    echo = () => { view.store.dispatch(confirmOptimisticSend({ slot: SLOT, sendId: 'send-1' })) }
    await ready()
    type('scroll down')
    enter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    await viewIs('mark')
    expect(slots).not.toHaveBeenCalled()
    expect(unconfirmedLine()).toBeNull()
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    await openIsland()
    expect(field().value).toBe('')
  })

  it('response-late, then no turn: the hold is released with one stop, and nothing is sent again', async () => {
    vi.spyOn(api, 'chatSlots').mockResolvedValue([{ key: SLOT, running: false }] as never)
    fx.sendTurn.mockImplementation(async () => { calls.push('sendTurn'); return { status: 'response-late', body: {} } })
    const view = mount(state('idle'))
    await ready()
    // The gateway still holds the run `ask` set going.
    vi.spyOn(api, 'getDesktopAgentState').mockResolvedValue(state('running'))
    type('scroll down')
    enter()
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    expect(unconfirmedLine()).toBeNull()
    expect(userRow(view.store)).toBeUndefined()
    expect(field().value).toBe('scroll down')
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
    expect(calls).toEqual(['summon', 'ask', 'sendTurn', 'stop'])
  })

  it('response-late, then no turn after the person pressed Stop: that Stop is the only one', async () => {
    let answerRows: (rows: unknown) => void = () => {}
    let answerState: (value: DesktopAgentState) => void = () => {}
    vi.spyOn(api, 'chatSlots').mockImplementation(() => new Promise(resolve => { answerRows = resolve }) as never)
    fx.sendTurn.mockImplementation(async () => { calls.push('sendTurn'); return { status: 'response-late', body: {} } })
    mount(state('idle'))
    await ready()
    // The State read the late send asks for is still out when the Stop lands.
    vi.spyOn(api, 'getDesktopAgentState').mockImplementation(() => new Promise(resolve => { answerState = resolve }))
    type('scroll down')
    enter()
    await waitFor(() => expect(api.chatSlots).toHaveBeenCalled())
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    // That read answers from before the stop: the run still held.
    await act(async () => {
      answerState(state('running'))
      answerRows([{ key: SLOT, running: false }])
    })
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1)
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
  })

  it('response-late, then no turn and no run held: no stop to send', async () => {
    vi.spyOn(api, 'chatSlots').mockResolvedValue([] as never)
    await sendWith({ status: 'response-late' })
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    expect(field().value).toBe('scroll down')
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
  })

  it('response-late, then nothing could be read: the words and the line stay, and so does Stop', async () => {
    vi.spyOn(api, 'chatSlots').mockRejectedValue(new ApiError(500, 'down'))
    const view = await sendWith({ status: 'response-late' })
    expect(await screen.findByTestId('desktop-agent-unconfirmed')).toBeInTheDocument()
    await waitFor(() => expect(api.chatSlots).toHaveBeenCalledTimes(1))
    await act(async () => {})
    expect(unconfirmedLine()).toBeInTheDocument()
    expect(field().value).toBe('scroll down')
    expect(userRow(view.store)?.meta?.optimistic).toBe(true)
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    expect(screen.queryByTestId('desktop-agent-error')).toBeNull()
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
  })

  it('a steer whose answer came too late puts the words back with the line', async () => {
    mount(state('running'), runningStore())
    await viewIs('mark')
    await openIsland()
    fx.sendTurn.mockResolvedValue({ status: 'response-late', body: {} })
    type('the other one')
    enter()
    expect(await screen.findByTestId('desktop-agent-unconfirmed')).toBeInTheDocument()
    expect(field().value).toBe('the other one')
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
  })

  /** The field's words steered into the running turn, the chat's answer held
   *  until the returned function gives it; with *echoed*, the gateway's echo
   *  of the steer lands first. */
  async function steerHeld(echoed: boolean) {
    let answerSend: (value: Record<string, unknown>) => void = () => {}
    const store = runningStore()
    mount(state('running'), store)
    await viewIs('mark')
    await openIsland()
    fx.sendTurn.mockImplementation(() => new Promise(resolve => { answerSend = resolve }))
    type('the other one')
    enter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    if (echoed) echoSteer(store, fx.sendTurn.mock.calls[0][0])
    return async (receipt: Record<string, unknown>) => { await act(async () => { answerSend({ body: {}, ...receipt }) }) }
  }

  it.each([
    ['answered too late', 'response-late'],
    ['lost on its way back', 'transport-error'],
  ])('a steer %s after the gateway echoed it stays sent: nothing comes back and no line or error shows', async (_how, status) => {
    const answer = await steerHeld(true)
    await answer({ status })
    expect(field().value).toBe('')
    expect(unconfirmedLine()).toBeNull()
    expect(screen.queryByTestId('desktop-agent-error')).toBeNull()
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
  })

  it('a steer lost on its way back with no echo puts the words back with the error', async () => {
    const answer = await steerHeld(false)
    await answer({ status: 'transport-error' })
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    expect(field().value).toBe('the other one')
    expect(unconfirmedLine()).toBeNull()
  })
})

/** Each summon's answer, held until the test gives it, in the order the panel
 *  asked. Every summon and its answer lands in `calls`. */
function holdSummons() {
  const answers: { answer: () => void; fail: () => void }[] = []
  vi.spyOn(api, 'summonDesktopAgent').mockImplementation(() => new Promise((resolve, reject) => {
    const n = answers.length + 1
    calls.push(`summon ${n}`)
    answers.push({
      answer: () => { calls.push(`summon ${n} answered`); resolve({ front_app: null }) },
      fail: () => { calls.push(`summon ${n} failed`); reject(new ApiError(500, 'down')) },
    })
  }))
  return answers
}

/** The panel in typing mode, with its State, and the summons the shortcut asks for. */
async function typingPanel() {
  const summons = holdSummons()
  localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
  const view = mount(state('idle'))
  await ready()
  return { summons, view }
}

/** The send is past the shell's live report: what it waits on next is the summon. */
async function pastLiveReport() {
  await waitFor(() => expect(bridge.reportState).toHaveBeenCalledWith(expect.objectContaining({ live: true, listening: false })))
  await act(async () => {})
}

describe('desktop agent panel: a request names the app of the newest summon', () => {
  it('a summon still out holds the ask until it answers', async () => {
    const { summons } = await typingPanel()
    act(() => shortcut())
    await waitFor(() => expect(summons).toHaveLength(1))
    type('close this window')
    enter()
    await pastLiveReport()
    expect(api.askDesktopAgent).not.toHaveBeenCalled()
    // Stop is on screen while the send waits.
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
    await act(async () => { summons[0].answer() })
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(calls).toEqual(['summon 1', 'summon 1 answered', 'ask', 'sendTurn'])
  })

  // Every way a request reaches `ask`: the field, the words voice input heard,
  // and a question card's answer.
  it.each([
    {
      sender: 'typed request',
      words: 'close this window',
      send: async () => { type('close this window'); enter() },
    },
    {
      sender: 'heard request',
      words: 'close this window',
      voice: true,
      send: async () => {
        await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: true })))
        act(() => shortcut())
        expect(fx.stopVoice).toHaveBeenLastCalledWith('send')
        act(() => fx.host?.setInput('close this window'))
        act(() => fx.host?.onAutoSubmit())
      },
    },
    {
      sender: 'question card\'s answer',
      words: 'Work',
      send: async (view: ReturnType<typeof mount>) => {
        act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, questions: [{ question: 'Which note?', options: [{ label: 'Groceries' }, { label: 'Work' }] }] })) })
        await viewIs('island')
        fireEvent.click(screen.getByText('Work'))
        fireEvent.click(screen.getByText('Submit'))
      },
    },
  ])('a $sender after a failed summon is not sent: the words stay with the send error', async ({ words, voice, send }) => {
    const summons = holdSummons()
    if (!voice) localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    const view = mount(state('idle'))
    await ready()
    act(() => shortcut())
    await waitFor(() => expect(summons).toHaveLength(1))
    await act(async () => { summons[0].fail() })
    await send(view)
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    expect(api.askDesktopAgent).not.toHaveBeenCalled()
    expect(fx.sendTurn).not.toHaveBeenCalled()
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    expect(field().value).toBe(words)
  })

  it('a send after the one a failed summon held back reads the app in front again, and goes once that answers', async () => {
    const { summons } = await typingPanel()
    act(() => shortcut())
    await waitFor(() => expect(summons).toHaveLength(1))
    await act(async () => { summons[0].fail() })
    type('close this window')
    enter()
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    expect(summons).toHaveLength(1)
    enter()
    await waitFor(() => expect(summons).toHaveLength(2))
    await act(async () => {})
    expect(api.askDesktopAgent).not.toHaveBeenCalled()
    await act(async () => { summons[1].answer() })
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(calls).toEqual(['summon 1', 'summon 1 failed', 'summon 2', 'summon 2 answered', 'ask', 'sendTurn'])
    expect(screen.queryByText(sendFailed())).toBeNull()
  })

  it('a send after the one a late summon held back reads the app in front again, not the late one', async () => {
    const { summons } = await typingPanel()
    act(() => shortcut())
    await waitFor(() => expect(summons).toHaveLength(1))
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      type('close this window')
      enter()
      await act(async () => {})
      await act(async () => { await vi.advanceTimersByTimeAsync(SUMMON_WAIT_TIMEOUT_MS) })
      expect(screen.getByText(sendFailed())).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
    enter()
    await waitFor(() => expect(summons).toHaveLength(2))
    await act(async () => { summons[0].answer() })
    expect(api.askDesktopAgent).not.toHaveBeenCalled()
    await act(async () => { summons[1].answer() })
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(calls).toEqual(['summon 1', 'summon 2', 'summon 1 answered', 'summon 2 answered', 'ask', 'sendTurn'])
  })

  it('a send after a retry\'s own summon failed reads the app in front once more', async () => {
    const { summons } = await typingPanel()
    act(() => shortcut())
    await waitFor(() => expect(summons).toHaveLength(1))
    await act(async () => { summons[0].fail() })
    type('close this window')
    enter()
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    enter()
    await waitFor(() => expect(summons).toHaveLength(2))
    await act(async () => { summons[1].fail() })
    await waitFor(() => expect(calls).toContain('summon 2 failed'))
    await act(async () => {})
    enter()
    await waitFor(() => expect(summons).toHaveLength(3))
    await act(async () => { summons[2].answer() })
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
  })

  it('a newer summon decides: the send waits for it, not for the one before', async () => {
    const { summons } = await typingPanel()
    act(() => shortcut())
    act(() => shortcut())
    await waitFor(() => expect(summons).toHaveLength(2))
    type('close this window')
    enter()
    await pastLiveReport()
    await act(async () => { summons[0].answer() })
    expect(api.askDesktopAgent).not.toHaveBeenCalled()
    await act(async () => { summons[1].answer() })
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(calls).toEqual(['summon 1', 'summon 2', 'summon 1 answered', 'summon 2 answered', 'ask', 'sendTurn'])
  })

  it('a newer summon that failed sends nothing, though the one before it answered', async () => {
    const { summons } = await typingPanel()
    act(() => shortcut())
    act(() => shortcut())
    await waitFor(() => expect(summons).toHaveLength(2))
    await act(async () => { summons[0].answer() })
    type('close this window')
    enter()
    await pastLiveReport()
    await act(async () => { summons[1].fail() })
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    expect(api.askDesktopAgent).not.toHaveBeenCalled()
    expect(field().value).toBe('close this window')
  })

  it('a summon before the newer one that failed does not hold the send back', async () => {
    const { summons } = await typingPanel()
    act(() => shortcut())
    act(() => shortcut())
    await waitFor(() => expect(summons).toHaveLength(2))
    await act(async () => { summons[0].fail() })
    await act(async () => { summons[1].answer() })
    type('close this window')
    enter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(calls).toEqual(['summon 1', 'summon 2', 'summon 1 failed', 'summon 2 answered', 'ask', 'sendTurn'])
    expect(screen.queryByText(sendFailed())).toBeNull()
  })

  it('a summon that does not answer in time sends nothing: the words stay with the send error', async () => {
    const { summons } = await typingPanel()
    act(() => shortcut())
    await waitFor(() => expect(summons).toHaveLength(1))
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      type('close this window')
      enter()
      // The shell takes the live report at once; the summon's bound starts then.
      await act(async () => {})
      await act(async () => { await vi.advanceTimersByTimeAsync(SUMMON_WAIT_TIMEOUT_MS - 1) })
      expect(screen.queryByText(sendFailed())).toBeNull()
      expect(api.askDesktopAgent).not.toHaveBeenCalled()
      await act(async () => { await vi.advanceTimersByTimeAsync(1) })
      expect(screen.getByText(sendFailed())).toBeInTheDocument()
      expect(api.askDesktopAgent).not.toHaveBeenCalled()
      expect(fx.sendTurn).not.toHaveBeenCalled()
      expect(field().value).toBe('close this window')
    } finally {
      vi.useRealTimers()
    }
  })

  it('a Stop while the summon is out sends nothing, keeps the words and is the one stop request', async () => {
    const { summons } = await typingPanel()
    act(() => shortcut())
    await waitFor(() => expect(summons).toHaveLength(1))
    type('close this window')
    enter()
    await pastLiveReport()
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    await act(async () => { summons[0].answer() })
    await viewIs('pill')
    expect(api.askDesktopAgent).not.toHaveBeenCalled()
    expect(fx.sendTurn).not.toHaveBeenCalled()
    expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1)
    expect(field().value).toBe('close this window')
    expect(screen.queryByText(sendFailed())).toBeNull()
  })
})

/** Enter where the focus is, as the person presses it: it reaches the field
 *  only while the field holds the focus. */
const bareEnter = () => fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Enter', code: 'Enter' })

/** The panel summoned in typing mode, its field focused as the shortcut leaves
 *  it and holding *words*. */
async function focusedField(words: string) {
  localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
  const view = mount(state('idle'))
  await ready()
  act(() => shortcut())
  await waitFor(() => expect(document.activeElement).toBe(field()))
  type(words)
  return view
}

/** *first* as the first answer, then the default one. */
function firstThen<T>(first: () => T | Promise<T>, then: () => T | Promise<T>) {
  let used = false
  return () => {
    if (used) return then()
    used = true
    return first()
  }
}

const askOk = { ok: true as const, slot: SLOT, session_key: 'session-1' }

describe('desktop agent panel: words a send did not deliver come back into a focused field', () => {
  const WHICH_NOTE = [{ question: 'Which note?', options: [{ label: 'Groceries' }, { label: 'Work' }] }]

  /** The field holds *words* and the focus, and a bare Enter sends them again,
   *  as far as `sendTurn`. */
  async function bareEnterSendsAgain(words: string, sentBefore = 0, asks = ['ask', 'sendTurn']) {
    expect(field().value).toBe(words)
    expect(document.activeElement).toBe(field())
    const from = calls.length
    bareEnter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(sentBefore + 1))
    expect(calls.slice(from)).toEqual(asks)
    expect(fx.sendTurn).toHaveBeenLastCalledWith(expect.objectContaining({ message: words, slot: SLOT }))
  }

  it('a live report the shell refused', async () => {
    let refuse = true
    installBridge('granted', async report => !(report.live && refuse))
    await focusedField('press 3 in Calculator')
    bareEnter()
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    await viewIs('pill')
    refuse = false
    await bareEnterSendsAgain('press 3 in Calculator')
  })

  it('a summon that failed: a bare Enter reads the app in front again, then asks', async () => {
    const summons = holdSummons()
    await focusedField('close this window')
    await act(async () => { summons[0].fail() })
    bareEnter()
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    await viewIs('pill')
    expect(document.activeElement).toBe(field())
    bareEnter()
    await waitFor(() => expect(summons).toHaveLength(2))
    await act(async () => { summons[1].answer() })
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(calls).toEqual(['summon 1', 'summon 1 failed', 'summon 2', 'summon 2 answered', 'ask', 'sendTurn'])
  })

  it('a summon that did not answer in time: a bare Enter reads the app in front again, then asks', async () => {
    const summons = holdSummons()
    await focusedField('close this window')
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      bareEnter()
      await act(async () => {})
      await act(async () => { await vi.advanceTimersByTimeAsync(SUMMON_WAIT_TIMEOUT_MS) })
      expect(screen.getByText(sendFailed())).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
    await viewIs('pill')
    expect(document.activeElement).toBe(field())
    bareEnter()
    await waitFor(() => expect(summons).toHaveLength(2))
    await act(async () => { summons[1].answer() })
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(calls.slice(-3)).toEqual(['summon 2 answered', 'ask', 'sendTurn'])
  })

  it.each([
    ['refused as busy', async () => ({ ok: false as const, error: 'desktop_agent_busy' }), () => i18nT('desktopAgent.panel.busy')],
    ['that threw', async () => { throw new ApiError(500, 'down') }, sendFailed],
  ])('an ask %s', async (_how, firstAsk, message) => {
    vi.spyOn(api, 'askDesktopAgent').mockImplementation(firstThen(
      () => { calls.push('ask'); return firstAsk() },
      async () => { calls.push('ask'); return askOk },
    ))
    await focusedField('open Notes')
    bareEnter()
    expect(await screen.findByText(message())).toBeInTheDocument()
    await viewIs('pill')
    await bareEnterSendsAgain('open Notes')
  })

  /** The first answer a send waits on, held for a Stop to land while it is out. */
  type Held = { out: () => Promise<unknown>; release: () => void }
  const HELD: [string, () => Held][] = [
    ['the shell has the live report', () => {
      let take: (took: boolean) => void = () => {}
      let held = false
      installBridge('granted', report => {
        if (!report.live || held) return Promise.resolve(true)
        held = true
        return new Promise<boolean>(resolve => { take = resolve })
      })
      return { out: () => waitFor(() => expect(held).toBe(true)), release: () => take(true) }
    }],
    ['the summon is out', () => {
      const summons = holdSummons()
      return { out: pastLiveReport, release: () => summons[0].answer() }
    }],
    ['ask is out', () => {
      let answerAsk: (value: typeof askOk) => void = () => {}
      vi.spyOn(api, 'askDesktopAgent').mockImplementation(firstThen(
        () => new Promise(resolve => { calls.push('ask'); answerAsk = resolve }),
        async () => { calls.push('ask'); return askOk },
      ))
      return { out: () => waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledTimes(1)), release: () => answerAsk(askOk) }
    }],
  ]

  it.each(HELD)('a Stop while %s', async (_while, hold) => {
    const held = hold()
    await focusedField('open Notes')
    bareEnter()
    await held.out()
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    await act(async () => { held.release() })
    await viewIs('pill')
    expect(fx.sendTurn).not.toHaveBeenCalled()
    await bareEnterSendsAgain('open Notes')
  })

  it('a send a Stop cancelled before its POST left', async () => {
    let answerSend: (value: Record<string, unknown>) => void = () => {}
    fx.sendTurn.mockImplementation(firstThen(
      () => new Promise(resolve => { calls.push('sendTurn'); answerSend = resolve }),
      sendDispatched,
    ))
    await focusedField('scroll down')
    bareEnter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    await act(async () => { answerSend({ status: 'response-late', unsent: true, body: {} }) })
    await viewIs('pill')
    await bareEnterSendsAgain('scroll down', 1)
  })

  it('a send that threw once its words had left the field', async () => {
    fx.sendTurn.mockImplementation(firstThen(
      async () => { calls.push('sendTurn'); throw new Error('lost') },
      sendDispatched,
    ))
    await focusedField('scroll down')
    bareEnter()
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    await bareEnterSendsAgain('scroll down', 1)
  })

  it.each([
    ['refused', { status: 'refused', reason: 'Session is gone' }, () => 'Session is gone'],
    ['transport-error', { status: 'transport-error' }, sendFailed],
  ])('a send the chat answered %s', async (_how, receipt, message) => {
    fx.sendTurn.mockImplementation(firstThen(
      async () => { calls.push('sendTurn'); return { body: {}, ...receipt } },
      sendDispatched,
    ))
    await focusedField('scroll down')
    bareEnter()
    expect(await screen.findByText(message())).toBeInTheDocument()
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    await viewIs('pill')
    await bareEnterSendsAgain('scroll down', 1)
  })

  it('a send answered too late that no turn took', async () => {
    vi.spyOn(api, 'chatSlots').mockResolvedValue([] as never)
    fx.sendTurn.mockImplementation(firstThen(
      async () => { calls.push('sendTurn'); return { status: 'response-late', body: {} } },
      sendDispatched,
    ))
    await focusedField('scroll down')
    bareEnter()
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    await bareEnterSendsAgain('scroll down', 1)
  })

  it('a question\'s answer a failed summon held back: a bare Enter sends it from the field', async () => {
    const summons = holdSummons()
    const view = await focusedField('')
    await act(async () => { summons[0].fail() })
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, questions: WHICH_NOTE })) })
    await viewIs('island')
    fireEvent.click(screen.getByText('Work'))
    fireEvent.click(screen.getByText('Submit'))
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    expect(field().value).toBe('Work')
    expect(document.activeElement).toBe(field())
    bareEnter()
    await waitFor(() => expect(summons).toHaveLength(2))
    await act(async () => { summons[1].answer() })
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledWith(expect.objectContaining({ message: 'Work', slot: SLOT })))
  })

  it('a question\'s answer while a send is out: the field takes the focus as the island opens', async () => {
    let answerSend: (value: Record<string, unknown>) => void = () => {}
    fx.sendTurn.mockImplementation(firstThen(
      () => new Promise(resolve => { calls.push('sendTurn'); answerSend = resolve }),
      sendDispatched,
    ))
    const view = await focusedField('open Notes')
    bareEnter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, questions: WHICH_NOTE })) })
    await viewIs('island')
    fireEvent.click(screen.getByText('Work'))
    fireEvent.click(screen.getByText('Submit'))
    await act(async () => { answerSend({ status: 'dispatched', body: {} }) })
    await openIsland()
    await bareEnterSendsAgain('Work', 1)
  })

  it('a question\'s answer whose wait is gone', async () => {
    vi.spyOn(api, 'answerQuestion').mockRejectedValue(new ApiError(404, 'gone'))
    const view = mount(state('idle'))
    await ready()
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: WHICH_NOTE })) })
    await viewIs('island')
    fireEvent.click(screen.getByText('Groceries'))
    fireEvent.click(screen.getByText('Submit'))
    await waitFor(() => expect(field().value).toBe('Groceries'))
    // No summon opened this panel, so the request reads the app in front itself.
    await bareEnterSendsAgain('Groceries', 0, ['summon', 'ask', 'sendTurn'])
  })

  // A press on Send takes the focus from the field, as a click does in the
  // panel's browser, and Send goes as the steer empties the field.
  it.each([
    ['refused', { status: 'refused', body: {}, reason: 'Session is gone' }],
    ['answered too late', { status: 'response-late', body: {} }],
  ])('a steer the chat %s', async (_how, receipt) => {
    mount(state('running'), runningStore())
    await viewIs('mark')
    await openIsland()
    fx.sendTurn.mockImplementation(firstThen(async () => receipt, async () => ({ status: 'dispatched', body: {} })))
    type('the other one')
    const send = screen.getByTestId('desktop-agent-send')
    send.focus()
    fireEvent.click(send)
    await waitFor(() => expect(field().value).toBe('the other one'))
    expect(document.activeElement).toBe(field())
    bareEnter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(2))
    expect(fx.sendTurn).toHaveBeenLastCalledWith({ slot: SLOT, message: 'the other one', steer: true, meta: { sendId: expect.any(String) } })
    expect(api.askDesktopAgent).not.toHaveBeenCalled()
  })

  /** A run that ended done, its reply (*answer*, none when '') on the run's
   *  face, which the person saw, then the panel summoned in typing mode with
   *  *words* in its focused field. */
  async function focusedFieldAfterARun(words: string, answer = 'It is 4.') {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      if (answer) view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply(answer) }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle', { run: { state: 'idle', reason: 'done', target_app: '' } }))
    })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-mark-face')).toHaveAttribute('data-ending', 'done'))
    // The pointer passes over the ending: it is seen, so the summons shows the pill.
    fireEvent.pointerEnter(screen.getByTestId('desktop-agent-mark-face'))
    fireEvent.pointerLeave(screen.getByTestId('desktop-agent-mark-face'))
    act(() => shortcut())
    await viewIs('pill')
    await waitFor(() => expect(document.activeElement).toBe(field()))
    type(words)
    return view
  }

  // The earlier run's steps and reply are still the feed, and the send's own
  // end is not that run's ending: no mark comes back with its reply.
  it.each([
    ['an ask refused as busy', () => i18nT('desktopAgent.panel.busy'), 0, () => {
      vi.spyOn(api, 'askDesktopAgent').mockImplementation(firstThen(
        async () => { calls.push('ask'); return { ok: false as const, error: 'desktop_agent_busy' } },
        async () => { calls.push('ask'); return askOk },
      ))
    }],
    ['a send the chat refused', () => 'Session is gone', 1, () => {
      fx.sendTurn.mockImplementation(firstThen(
        async () => { calls.push('sendTurn'); return { status: 'refused', reason: 'Session is gone', body: {} } },
        sendDispatched,
      ))
    }],
  ])('after an earlier run ended: %s shows the pill, not that run\'s mark', async (_how, message, sentBefore, arrange) => {
    arrange()
    await focusedFieldAfterARun('open Notes')
    bareEnter()
    await waitFor(() => expect(fx.disarmForSend).toHaveBeenCalled())
    await viewIs('pill')
    expect(screen.getByText(message())).toBeInTheDocument()
    expect(screen.queryByTestId('desktop-agent-mark-face')).toBeNull()
    await bareEnterSendsAgain('open Notes', sentBefore)
  })

  it('after an earlier run ended: a Stop that answers after its send gave the words back still leaves the pill', async () => {
    let answerAsk: (value: typeof askOk) => void = () => {}
    vi.spyOn(api, 'askDesktopAgent').mockImplementation(firstThen(
      () => new Promise(resolve => { calls.push('ask'); answerAsk = resolve }),
      async () => { calls.push('ask'); return askOk },
    ))
    let answerStop: (value: DesktopAgentState) => void = () => {}
    vi.spyOn(api, 'stopDesktopAgent').mockImplementation(firstThen(
      () => new Promise<DesktopAgentState>(resolve => { answerStop = resolve }),
      async () => state('idle'),
    ))
    // An earlier run that ended on its steps alone: no reply reads its State's
    // running as answered.
    const view = await focusedFieldAfterARun('open Notes', '')
    bareEnter()
    await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledTimes(1))
    // The gateway's frame for the hold `ask` set running reaches the panel.
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    // The words come back while the run still reads live; the Stop's answer
    // ends it a render later.
    await act(async () => { answerAsk(askOk) })
    expect(screen.getByTestId('desktop-agent-mark-face')).toBeInTheDocument()
    await act(async () => { answerStop(state('stopped', { run: { state: 'stopped', reason: 'person', target_app: '' } })) })
    await viewIs('pill')
    expect(screen.queryByTestId('desktop-agent-mark-face')).toBeNull()
    expect(bridge.hidePanel).not.toHaveBeenCalled()
    await bareEnterSendsAgain('open Notes')
  })

  it('after an earlier run ended: a Stop while ask is out shows the pill, and the panel stays', async () => {
    let answerAsk: (value: typeof askOk) => void = () => {}
    vi.spyOn(api, 'askDesktopAgent').mockImplementation(firstThen(
      () => new Promise(resolve => { calls.push('ask'); answerAsk = resolve }),
      async () => { calls.push('ask'); return askOk },
    ))
    await focusedFieldAfterARun('open Notes')
    bareEnter()
    await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    await act(async () => { answerAsk(askOk) })
    await viewIs('pill')
    expect(bridge.hidePanel).not.toHaveBeenCalled()
    await bareEnterSendsAgain('open Notes')
  })
})

describe('desktop agent panel: words typed while a send waits', () => {
  // The send waits on `ask` with its words still in the field, which the
  // island shows once the mark is opened; what is typed there is not sent.
  it.each([
    ['added after the words that went', 'open Notes and then Safari', 'and then Safari'],
    ['typed in place of them', 'close Safari', 'close Safari'],
    ['none: the words that went', 'open Notes', ''],
  ])('stay in the field once the send goes: %s', async (_how, typed, after) => {
    let answerAsk: (value: typeof askOk) => void = () => {}
    vi.spyOn(api, 'askDesktopAgent').mockImplementation(() => new Promise(resolve => { calls.push('ask'); answerAsk = resolve }))
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    mount(state('idle'))
    await ready()
    type('open Notes')
    enter()
    await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledTimes(1))
    await openIsland()
    expect(field().value).toBe('open Notes')
    type(typed)
    await act(async () => { answerAsk(askOk) })
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(fx.sendTurn).toHaveBeenCalledWith(expect.objectContaining({ message: 'open Notes', slot: SLOT }))
    expect(field().value).toBe(after)
  })
})
