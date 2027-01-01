/**
 * The hands-free session inside the desktop agent panel: the shortcut opens it,
 * an utterance's end goes to it rather than to the field's send, what is said
 * is sent (or, during a run, steered into its turn), a
 * Stop, a switch or the session's end made while an answer is out wins, a live run's state is the
 * status while the session listens, Escape twice, the shortcut and
 * the panel window hiding close it, and a finished run gives way to the
 * listening pill rather than hiding the panel. The session's own rules are `useHandsFreeSession.test.tsx`'s.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { bridge, calls, commandD, echoSteer, endDesktopAgentPageCase, enter, escape, field, fx, mount, panel, panelHidden, press, ready, reply, resetDesktopAgentPageCase, sendFailed, shellStop, shortcut, SLOT, state, tool, type, viewIs } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
import { appendSlotMessage, resolveNativeApprovalRows, setVoicePlaying, setVoicePreparing, sseChatMessageUpdate, startServerTurn, syncSlotRunningFromServer } from '../../store/chatSlice'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { i18nT } from '../../i18n/t'
import { UNSENT_WORDS_STORAGE_KEY } from './useDesktopAgentPanel'
import { _resetSpoken, noteAudible } from '../../lib/spokenLines'

/** The system's reduced motion setting, for the cases that turn it on. */
const motion = vi.hoisted(() => ({ reduced: false }))
vi.mock('../../hooks/useReducedMotion', () => ({ useReducedMotion: () => motion.reduced }))

beforeEach(() => {
  resetDesktopAgentPageCase()
  motion.reduced = false
  // A test may answer the microphone read or a state report itself; each case
  // starts from the bridge's own answers.
  bridge.getMicStatus.mockReset()
  bridge.reportState.mockReset()
  fx.stopVoice.mockReset()
})

afterEach(() => {
  // A case may answer the send itself; its answer ends with the case.
  fx.sendTurn.mockReset()
  endDesktopAgentPageCase()
})

/** Open a session from the shortcut on an idle panel. */
async function openSession() {
  const view = mount(state('idle'))
  await ready()
  await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
  act(() => shortcut())
  await waitFor(() => expect(fx.startVoice).toHaveBeenCalledWith({ duplex: true, silent: false, wanted: expect.any(Function) }))
  await waitFor(() => expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening'))
  return view
}

/** One utterance: the words dictation wrote into the field, then its end. */
function say(words: string) {
  act(() => {
    fx.host?.setInput(words)
    fx.host?.onAutoSubmit()
  })
}

const sentMessages = () => fx.sendTurn.mock.calls.map(([arg]) => (arg as { message: string; steer?: boolean }))

describe('desktop agent panel: the hands-free session', () => {
  it('the shortcut in voice mode opens it with a capture that leaves a reply playing', async () => {
    await openSession()
    expect(panel()).toHaveAttribute('data-view', 'pill')
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: true })))
  })

  it('words the recognizer kept for a minute, all read by the voice since, are its own sound', async () => {
    const began = Date.parse('2026-01-01T12:00:00Z')
    const now = vi.spyOn(Date, 'now').mockReturnValue(began)
    await openSession()
    act(() => { noteAudible('I opened the first file.') })
    act(() => { noteAudible(null) })
    now.mockReturnValue(began + 60_000)
    act(() => { noteAudible('It lists tools for winter.') })
    act(() => { noteAudible(null) })
    act(() => { fx.host?.setInput('I opened the first file. It lists tools for winter.') })
    act(() => { fx.host?.onAutoSubmit(false, began) })
    await waitFor(() => expect(field().value).toBe(''))
    say('open Notes')
    await waitFor(() => expect(sentMessages()).toHaveLength(1))
    expect(sentMessages()[0]).toMatchObject({ message: 'open Notes' })
  })

  // The stream reports its failure and ends the capture in one handler, so the
  // panel sees both in one commit: an error frame, or a socket that closed
  // mid-utterance with no frame (its last words delivered with it).
  it.each([
    ['an error frame (`stt_decode_failed`)', 'lib.sttProviders.stream_error_decode_failed'],
    ['a socket that closed mid-utterance', 'hooks.useStreamingStt.stt_connection_lost'],
  ])('%s keeps the words heard in the field, shows the error and ends listening', async (_case, key) => {
    await openSession()
    act(() => fx.host?.setInput('Kuro, tell me about the soul'))
    act(() => {
      fx.voiceError = i18nT(key)
      fx.setRecording?.(false)
    })
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false })))
    expect(field()).toHaveValue('Kuro, tell me about the soul')
    expect(screen.getByTestId('desktop-agent-voice-error')).toHaveTextContent(i18nT(key))
    expect(fx.startVoice).toHaveBeenCalledTimes(1)
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })

  it('while a reply is read aloud the face says so: the speaking ghost in its filled ring and Reading aloud, whatever plays; Listening again once it ends', async () => {
    const view = await openSession()
    const listeningWord = i18nT('desktopAgent.panel.status_listening')
    const speakingWord = i18nT('desktopAgent.panel.status_speaking')
    expect(field()).toHaveAttribute('placeholder', listeningWord)
    expect(field().tabIndex).toBe(0)
    fx.level = 1
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    expect(field()).toHaveClass('sr-only')
    // Its ring does not follow the microphone.
    expect(screen.getByTestId('desktop-agent-ring').style.getPropertyValue('--da-ring-w')).toBe('2px')
    // Tab does not land on what nobody sees.
    expect(field().tabIndex).toBe(-1)
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(speakingWord)
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'speaking')
    expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-ring', 'speaking')
    // The line says Reading aloud before the first sentence plays and while one plays.
    expect(screen.getByTestId('desktop-agent-speaking-words')).toHaveTextContent(speakingWord)
    act(() => { noteAudible('I added milk to your Groceries note.') })
    expect(screen.getByTestId('desktop-agent-speaking-words')).toHaveTextContent(speakingWord)
    act(() => { noteAudible(null) })
    act(() => { view.store.dispatch(setVoicePlaying(false)) })
    expect(field()).toHaveAttribute('placeholder', listeningWord)
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(listeningWord)
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening')
  })

  it('with streaming off the shortcut starts one plain capture, since only a stream ends an utterance', async () => {
    fx.streaming = false
    mount(state('idle'))
    await ready()
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(fx.startVoice).toHaveBeenCalledTimes(1))
    expect(fx.startVoice).toHaveBeenCalledWith({ wanted: expect.any(Function) })
  })

  it('an utterance that names the agent is sent without the name, and the capture is not ended twice', async () => {
    await openSession()
    say('Kiro, open Calculator')
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sentMessages()[0]).toMatchObject({ message: 'open Calculator' })
    expect(calls).toContain('ask')
    // The session cut the utterance off its one capture, which records on; the
    // send leaves that capture alone.
    expect(fx.cutUtterance).toHaveBeenCalledTimes(1)
    expect(fx.disarmForSend).not.toHaveBeenCalled()
    expect(fx.startVoice).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['Kiro, open Mail', 'open Mail'],
    ['Hey Kiro Crew, open Mail', 'open Mail'],
    ['Kiro, what is Kiro Crew?', 'what is Kiro Crew?'],
  ])('"%s", the name said first, sends "%s"', async (utterance, message) => {
    await openSession()
    say(utterance)
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sentMessages()[0]).toMatchObject({ message })
  })

  it('a sentence with no name in it is sent, also one that only mentions the agent', async () => {
    await openSession()
    say('Tell Kiro Crew to open Mail when you get back')
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sentMessages()[0]).toMatchObject({ message: 'Tell Kiro Crew to open Mail when you get back' })
  })

  it('phrases said while a request is on its way join it once its turn has begun, in the order they were said: one ask, one chat, nothing back in the field', async () => {
    let taken: (receipt: unknown) => void = () => {}
    fx.sendTurn.mockImplementationOnce(() => new Promise(resolve => { taken = resolve }))
    const view = await openSession()
    say('open Notes')
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    say('and Mail')
    say('no, Calendar')
    await act(async () => {})
    await act(async () => { taken({ status: 'dispatched', body: {} }) })
    // Taken, and its turn has not begun: asked now, the gateway would refuse them.
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
    expect(field().value).toBe('')
    act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running'))
      view.store.dispatch(startServerTurn({ slot: SLOT, epoch: 0 }))
    })
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(2))
    expect(api.askDesktopAgent).toHaveBeenCalledTimes(1)
    expect(field().value).toBe('')
    expect(screen.queryByText(sendFailed())).toBeNull()
    expect(sentMessages().slice(1)).toMatchObject([{ message: 'and Mail\nno, Calendar', steer: true }])
  })

  it('what waits for that turn comes back into the field when the listening ends first', async () => {
    await openSession()
    say('open Notes')
    say('and Mail')
    escape()
    escape()
    await waitFor(() => expect(field().value).toBe('open Notes and Mail'))
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })

  /** A session over a run whose turn asks for an approval, with *phrases* said since. */
  async function overACard(...phrases: string[]) {
    const view = await openSession()
    act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running'))
      view.store.dispatch(startServerTurn({ slot: SLOT, epoch: 0 }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'permission', content: 'Click in Notes', cls: 'msg msg-p', meta: { approval_id: 'ap-1', tool_call_id: 'call-1' } } }))
    })
    await screen.findByTestId('desktop-agent-voice-bar')
    expect(screen.queryByTestId('desktop-agent-sending')).toBeNull()
    for (const words of phrases) say(words)
    await act(async () => {})
    expect(fx.sendTurn).not.toHaveBeenCalled()
    const settle = (decision: string) => act(async () => { view.store.dispatch(resolveNativeApprovalRows({ id: 'ap-1', slot: SLOT, decision })) })
    return { view, settle }
  }
  it('over an open card, whose ring says that it waits, level bars say that the microphone hears: a wave in silence too, and no control', async () => {
    await overACard()
    expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-ring', 'attention')
    const bars = within(screen.getByTestId('desktop-agent-voice-bar')).getByTestId('desktop-agent-bars')
    expect(bars).toHaveAttribute('aria-hidden', 'true')
    expect([...bars.children].map(bar => (bar as HTMLElement).style.height)).toEqual(['3px', '5px', '7px', '5px', '3px'])
    expect(bars.closest('button, [role="button"], .cursor-pointer')).toBeNull()
  })

  const sendingWord = () => i18nT('pages.chat.elicitationCard.sending')

  it.each(['approved', 'rejected', 'expired'])('phrases said over an open approval wait for its answer, read as Sending, and join the turn in order: %s', async decision => {
    const { settle } = await overACard('use the blue one', 'scroll down', 'scroll down')
    expect(screen.getByTestId('desktop-agent-approval')).toBeInTheDocument()
    expect(within(screen.getByTestId('desktop-agent-voice-bar')).getByTestId('desktop-agent-sending')).toHaveTextContent(sendingWord())
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(sendingWord())
    await settle(decision)
    expect(sentMessages()).toMatchObject([
      { message: 'use the blue one\nscroll down\nscroll down', steer: true, meta: { spoken: true } },
    ])
    expect(screen.queryByTestId('desktop-agent-sending')).toBeNull()
    expect(screen.getByTestId('desktop-agent-status')).not.toHaveTextContent(sendingWord())
  })

  it('phrases said while a steer is on its way wait for its answer, and go together; refused, they come back in order', async () => {
    const settle = await voiceSteerHeld(false)
    say('open Mail')
    say('no, Calendar')
    await act(async () => {})
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
    await settle({ status: 'dispatched', body: { steered: true } })
    expect(sentMessages().map(m => m.message)).toEqual(['use the blue one', 'open Mail\nno, Calendar'])
    await settle({ status: 'refused', reason: 'no' })
    expect(field()).toHaveValue('open Mail no, Calendar')
    expect(fx.sendTurn).toHaveBeenCalledTimes(2)
  })

  it('a phrase said again before the turn read it waits until it did, or goes with the next one', async () => {
    const view = await openSession()
    const row = (words: string, steerState: string, mid: string) => act(async () => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'user', content: words, cls: 'msg msg-u', ts: mid, meta: { steer: true, steerState, mid } } }))
    })
    act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running'))
      view.store.dispatch(startServerTurn({ slot: SLOT, epoch: 0 }))
    })
    // One a Stop left unread in the turn before holds nothing back.
    await row('open Mail', 'written', 'm-0')
    await act(async () => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'user', content: 'go on', cls: 'msg msg-u' } })) })
    say('open Mail')
    await waitFor(() => expect(sentMessages().map(m => m.message)).toEqual(['open Mail']))
    fx.sendTurn.mockClear()
    await row('scroll down', 'written', 'm-1')
    say('scroll down')
    await act(async () => {})
    expect(fx.sendTurn).not.toHaveBeenCalled()
    say('now stop')
    await waitFor(() => expect(sentMessages().map(m => m.message)).toEqual(['scroll down\nnow stop']))
    await row('and Mail', 'written', 'm-2')
    say('and Mail')
    await act(async () => { view.store.dispatch(sseChatMessageUpdate({ slot: SLOT, ts: 'm-2', meta: { steer: true, steerState: 'consumed', mid: 'm-2' } })) })
    await waitFor(() => expect(sentMessages().map(m => m.message)).toEqual(['scroll down\nnow stop', 'and Mail']))
  })

  it('a phrase said again waits while the row of the first has not come, though that one was answered', async () => {
    const settle = await voiceSteerHeld(false)
    say('use the blue one')
    await settle({ status: 'dispatched', body: { steered: true } })
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
  })

  it('an approval left open by a turn before holds no phrase of this one back', async () => {
    const { view } = await overACard()
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'permission', content: 'Click', cls: 'msg msg-p', meta: { approval_id: 'ap-0', outlives_turn: '1' } } })) })
    await act(async () => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'user', content: 'go on', cls: 'msg msg-u' } })) })
    expect(screen.getByTestId('desktop-agent-approval')).toBeInTheDocument()
    say('use the blue one')
    await waitFor(() => expect(sentMessages()).toMatchObject([{ message: 'use the blue one', steer: true }]))
  })

  it('a Stop ends a spoken steer that has not left: its words come back, with no line that they may have gone', async () => {
    const settle = await voiceSteerHeld(false)
    const { stopHold, wanted } = fx.sendTurn.mock.calls[0][0] as { stopHold?: unknown; wanted: () => boolean }
    expect(stopHold).toBeInstanceOf(AbortController)
    expect(wanted()).toBe(true)
    escape()
    escape()
    expect(wanted()).toBe(false)
    await settle({ status: 'response-late', unsent: true })
    expect(field()).toHaveValue('use the blue one')
    expect(screen.queryByTestId('desktop-agent-unconfirmed')).toBeNull()
  })

  it('a phrase that waits for a steer comes back behind it when the listening ends first and the steer is refused', async () => {
    const settle = await voiceSteerHeld(false)
    say('no, Calendar')
    escape()
    escape()
    await act(async () => {})
    expect(fieldWords()).toBe('')
    await settle({ status: 'refused', reason: 'no' })
    expect(field()).toHaveValue('use the blue one no, Calendar')
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
  })

  it('a refused steer whose panel went comes back before the phrase said after it', async () => {
    const settle = await voiceSteerHeld(false)
    say('no, Calendar')
    cleanup()
    expect(localStorage.getItem(UNSENT_WORDS_STORAGE_KEY)).toBe('no, Calendar')
    await settle({ status: 'refused', reason: 'no' })
    expect(localStorage.getItem(UNSENT_WORDS_STORAGE_KEY)).toBe('use the blue one no, Calendar')
  })

  it('a refused steer comes back before the phrase said after it in the panel that came since too', async () => {
    const settle = await voiceSteerHeld(false)
    say('no, Calendar')
    cleanup()
    mount(state('idle'))
    await ready()
    expect(field()).toHaveValue('no, Calendar')
    type('no, Calendar please, no, Calendar')
    await settle({ status: 'refused', reason: 'no' })
    expect(field()).toHaveValue('use the blue one no, Calendar please, no, Calendar')
  })

  it.each([false, true])('a refused steer comes back before the phrase said after it in a panel that listens again (mid-phrase: %s)', async mid => {
    const settle = await voiceSteerHeld(false)
    say('no, Calendar')
    cleanup()
    await openSession()
    if (mid) act(() => fx.host?.setInput('no, Calendar and'))
    await settle({ status: 'refused', reason: 'no' })
    escape()
    escape()
    await waitFor(() => expect(field()).toHaveValue('use the blue one no, Calendar'))
  })

  it('a request that fails brings back the phrases said after it, and none goes by itself', async () => {
    let refuse = () => {}
    vi.spyOn(api, 'askDesktopAgent').mockImplementation(() => new Promise(resolve => { refuse = () => resolve({ ok: false, error: 'offline' }) }))
    await openSession()
    say('open Notes')
    await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledTimes(1))
    say('and add milk')
    await act(async () => { refuse() })
    expect(field()).toHaveValue('open Notes and add milk')
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    expect(api.askDesktopAgent).toHaveBeenCalledTimes(1)
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })

  it('a phrase said to a paused run whose turn is over is a request, and waits for no Resume', async () => {
    const view = await openSession()
    vi.spyOn(api, 'getDesktopAgentState').mockResolvedValue(state('paused'))
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('paused')) })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(i18nT('desktopAgent.panel.status_paused')))
    // The approval that turn left open waits for the person, not for these words.
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'permission', content: 'Click', cls: 'msg msg-p', meta: { approval_id: 'ap-0', outlives_turn: '1' } } })) })
    say('open Notes')
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sentMessages()[0].message).toBe('open Notes')
    expect(sentMessages()[0].steer).toBeUndefined()
  })

  it('a phrase said over an approval is the next request when the run ends with the card', async () => {
    const { view, settle } = await overACard('use the blue one')
    await act(async () => {
      view.store.dispatch(syncSlotRunningFromServer({ slot: SLOT, running: false, stopping: false }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle'))
    })
    await settle('expired')
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sentMessages()[0].message).toBe('use the blue one')
    expect(sentMessages()[0].steer).toBeUndefined()
    expect(api.askDesktopAgent).toHaveBeenCalledTimes(1)
  })

  it('a Stop over an approval works at once, and the phrases that waited come back into the field', async () => {
    const { view, settle } = await overACard('use the blue one', 'and close it')
    const stop = vi.spyOn(api, 'stopDesktopAgent').mockResolvedValue(state('idle'))
    fireEvent.click(within(screen.getByTestId('desktop-agent-approval')).getByTestId('desktop-agent-stop'))
    expect(stop).toHaveBeenCalledTimes(1)
    await act(async () => { view.store.dispatch(syncSlotRunningFromServer({ slot: SLOT, running: false, stopping: false })) })
    await settle('rejected')
    await waitFor(() => expect(field().value).toBe('use the blue one and close it'))
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })

  it('during a run, Stop listening is beside the field under it, and Stop keeps its box', async () => {
    const view = await openSession()
    act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running'))
      view.store.dispatch(startServerTurn({ slot: SLOT, epoch: 0 }))
    })
    await viewIs('island')
    const stop = within(screen.getByTestId('desktop-agent-run-row')).getByTestId('desktop-agent-stop')
    expect(within(screen.getByTestId('desktop-agent-field-row')).getByTestId('desktop-agent-stop-listening')).toBeInTheDocument()
    // The session ends: the same Stop in the same place.
    escape()
    escape()
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: true, listening: false })))
    expect(screen.queryByTestId('desktop-agent-stop-listening')).toBeNull()
    expect(screen.getByTestId('desktop-agent-stop')).toBe(stop)
    expect(stop).toHaveClass('h-7')
  })

  it('the voice failed with no speech model downloaded: Open settings in Retry\'s place opens them in the main window, and starts nothing', async () => {
    await openSession()
    act(() => {
      // The words of the language it failed in, changed since: the code says the cause.
      fx.voiceError = 'Das Sprachmodell ist noch nicht bereit.'
      fx.voiceErrorCode = 'stt_model_missing'
      fx.setRecording?.(false)
    })
    const face = await screen.findByTestId('desktop-agent-voice-failed')
    expect(within(face).getAllByRole('button').map(b => b.textContent)).toEqual([i18nT('components.voiceDisabledModal.open_settings'), i18nT('components.chatInput.type_label'), ''])
    // The line names the way out, not another try, which would fail the same way.
    expect(screen.getByTestId('desktop-agent-voice-error')).toHaveTextContent(i18nT('components.voiceDisabledModal.model_not_downloaded_open_settings'))
    expect(fx.startVoice).toHaveBeenCalledTimes(1)
    fireEvent.click(within(face).getByTestId('desktop-agent-voice-download'))
    expect(fx.forwardToMain).toHaveBeenCalledExactlyOnceWith({ path: expect.stringContaining('voice') })
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
    expect(bridge.hidePanel).toHaveBeenCalledWith(true)
    expect(fx.startVoice).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['its provider has no sign-in', 'stt_provider_unavailable', 'Not signed in to Acme. Sign in with your Acme account to use it.', '/settings/voice'],
    ['the own model file is unusable', 'stt_custom_model_unusable', 'Your own speech model file could not be used.', '/settings/voice'],
    ['Live conversation lacks a step', 'duplex_not_ready', 'Live conversation isn’t set up.', '/settings/computer-use'],
  ])('the voice failed because %s: the words sent are the line, and Open settings stands in Retry\'s place', async (_why, code, reason, path) => {
    await openSession()
    act(() => {
      fx.voiceError = reason
      fx.voiceErrorCode = code
      fx.setRecording?.(false)
    })
    const face = await screen.findByTestId('desktop-agent-voice-failed')
    expect(within(face).getAllByRole('button').map(b => b.textContent)).toEqual([i18nT('components.voiceDisabledModal.open_settings'), i18nT('components.chatInput.type_label'), ''])
    expect(screen.getByTestId('desktop-agent-voice-error')).toHaveTextContent(reason)
    fireEvent.click(within(face).getByTestId('desktop-agent-voice-download'))
    expect(fx.forwardToMain).toHaveBeenCalledExactlyOnceWith({ path })
    expect(fx.startVoice).toHaveBeenCalledTimes(1)
  })

  it('the voice failed: Retry listens again the way the shortcut does, and the listening face takes the face\'s place', async () => {
    await openSession()
    act(() => {
      fx.voiceError = i18nT('lib.sttProviders.stream_error_decode_failed')
      fx.setRecording?.(false)
    })
    const face = await screen.findByTestId('desktop-agent-voice-failed')
    const retry = within(face).getByTestId('desktop-agent-voice-retry')
    expect(retry).toHaveAccessibleName(i18nT('pages.settings.computerUsePanel.retry'))
    // Retry, then Type instead: the reason's "try again" has its control first.
    expect(within(face).getAllByRole('button').map(b => b.dataset.testid)).toEqual(['desktop-agent-voice-retry', 'desktop-agent-type-instead', 'desktop-agent-hide'])
    expect(fx.startVoice).toHaveBeenCalledTimes(1)
    retry.focus()
    fireEvent.click(retry)
    // A session again, through the panel's own path: a new duplex capture.
    await waitFor(() => expect(fx.startVoice).toHaveBeenCalledTimes(2))
    expect(fx.startVoice).toHaveBeenLastCalledWith({ duplex: true, silent: false, wanted: expect.any(Function) })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening'))
    expect(screen.queryByTestId('desktop-agent-voice-failed')).toBeNull()
    expect(screen.queryByTestId('desktop-agent-voice-error')).toBeNull()
    // Its keys go to Stop listening, which stands where the face's controls were.
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('desktop-agent-stop-listening')))
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: true })))
  })

  it.each([
    'lib.sttProviders.stream_error_session_failed', 'lib.sttProviders.stream_error_decode_failed',
    'hooks.useStreamingStt.stt_error', 'hooks.useVoiceInput.transcription_request_failed', 'hooks.useStreamingStt.stt_connection_lost',
  ])('a voice that failed (%s) shows its error once, in an ErrorNotice under the short word', async key => {
    await openSession()
    act(() => {
      fx.voiceError = i18nT(key)
      fx.setRecording?.(false)
    })
    const face = await screen.findByTestId('desktop-agent-voice-failed')
    expect(screen.getAllByRole('alert')).toEqual([screen.getByTestId('desktop-agent-voice-error')])
    expect(screen.getByTestId('desktop-agent-voice-error')).toHaveTextContent(i18nT(key))
    // The word is the state's, for the eye.
    const word = within(face).getByTestId('desktop-agent-voice-failed-word')
    expect(word).toHaveTextContent(i18nT('desktopAgent.panel.voice_failed'))
    expect(word).toHaveAttribute('aria-hidden', 'true')
  })

  it('the voice failed with nothing heard: a short word and Type instead, the full reason the error line under them, and the ghost no button', async () => {
    await openSession()
    const reason = i18nT('lib.sttProviders.stream_error_model_missing')
    act(() => {
      fx.voiceError = reason
      fx.setRecording?.(false)
    })
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false })))
    const face = await screen.findByTestId('desktop-agent-voice-failed')
    // The row's own words are the short word; the full reason is the error
    // line under the row, as on every face, with no hand-off.
    const shown = [...face.querySelectorAll('[aria-hidden="true"]')].map(el => el.textContent).join('')
    expect(shown).toBe(i18nT('desktopAgent.panel.voice_failed'))
    const alert = screen.getByTestId('desktop-agent-voice-error')
    expect(face).not.toContainElement(alert)
    expect(screen.getByTestId('desktop-agent-notes')).toContainElement(alert)
    expect(alert).toHaveAttribute('role', 'alert')
    expect(alert).not.toHaveClass('sr-only')
    expect(alert).toHaveTextContent(reason)
    expect(alert).not.toHaveTextContent(i18nT('components.askAgent.ask_the_agent'))
    expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-ring', 'error')
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'stopped')
    fireEvent.click(screen.getByTestId('desktop-agent-type-instead'))
    await waitFor(() => expect(document.activeElement).toBe(field()))
    expect(screen.getByTestId('desktop-agent-mode')).toHaveAttribute('data-mode', 'typing')
  })

  it('a capture that fails as a run ended shows its reason too, under the field, with no hand-off', async () => {
    const view = await openSession()
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await viewIs('island')
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } }) })
    await waitFor(() => expect(panel()).toHaveAttribute('data-live', 'false'))
    const reason = i18nT('lib.sttProviders.stream_error_decode_failed')
    act(() => {
      fx.voiceError = reason
      fx.setRecording?.(false)
    })
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false })))
    const alert = screen.getByTestId('desktop-agent-voice-error')
    expect(screen.getByTestId('desktop-agent-island')).toContainElement(alert)
    expect(alert).toHaveAttribute('role', 'alert')
    expect(alert).toHaveTextContent(reason)
    expect(alert).not.toHaveTextContent(i18nT('components.askAgent.ask_the_agent'))
  })

  it('Stop listening ends the session and any reply still to come, sends nothing, and the switch is still voice', async () => {
    await openSession()
    const row = screen.getByTestId('desktop-agent-voice-row')
    const stopListening = within(row).getByTestId('desktop-agent-stop-listening')
    expect(stopListening).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_listening'))
    expect(stopListening).toHaveAttribute('title', i18nT('desktopAgent.panel.stop_listening'))
    // In the slot, first on the face.
    expect(row.firstElementChild).toBe(stopListening)
    fx.stopSpeaking.mockClear()
    fireEvent.click(stopListening)
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false })))
    // Nothing plays or loads, but the reply may still be on its way: its
    // sentences would be read aloud after the session ended.
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('desktop-agent-stop-listening')).toBeNull()
    expect(screen.getByTestId('desktop-agent-mode')).toHaveAttribute('data-mode', 'voice')
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })

  it('while a reply is read aloud the same stop is Stop reading: it stops only the reply, and the session listens on', async () => {
    const view = await openSession()
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    const row = screen.getByTestId('desktop-agent-voice-row')
    const stopVoice = within(row).getByTestId('desktop-agent-stop-listening')
    expect(stopVoice).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_voice'))
    expect(stopVoice).toHaveAttribute('title', i18nT('desktopAgent.panel.stop_voice'))
    expect(stopVoice).toHaveAttribute('data-desktop-agent-slot', 'stop-reading')
    // A recorder's stop with its name in sight, said once: the name is the
    // button's own.
    expect(stopVoice.querySelector('svg[data-desktop-agent-glyph="circle-stop"]')).not.toBeNull()
    const name = within(stopVoice).getByTestId('desktop-agent-stop-name')
    expect(name).toHaveTextContent(i18nT('desktopAgent.panel.stop_voice'))
    expect(name).toHaveAttribute('aria-hidden', 'true')
    // The reply ends: the stop is Stop listening again, in the same slot.
    act(() => { view.store.dispatch(setVoicePlaying(false)) })
    const stopListening = within(row).getByTestId('desktop-agent-stop-listening')
    expect(stopListening).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_listening'))
    expect(stopListening).toHaveAttribute('data-desktop-agent-slot', 'stop-listening')
    expect(stopListening.querySelector('svg[data-desktop-agent-glyph="circle-stop"]')).not.toBeNull()
    expect(within(stopListening).getByTestId('desktop-agent-stop-name')).toHaveTextContent(i18nT('desktopAgent.panel.stop_listening'))
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    const again = within(row).getByTestId('desktop-agent-stop-listening')
    expect(again).toHaveAttribute('data-desktop-agent-slot', 'stop-reading')
    expect(within(row).getAllByRole('button').map(b => b.dataset.testid)).toEqual(['desktop-agent-stop-listening', 'desktop-agent-hide'])
    fx.stopSpeaking.mockClear()
    bridge.reportState.mockClear()
    fireEvent.click(again)
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
    // The reply stops; the stop is Stop listening again, and the session listens.
    act(() => { view.store.dispatch(setVoicePlaying(false)) })
    expect(within(row).getByTestId('desktop-agent-stop-listening')).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_listening'))
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening')
    expect(bridge.reportState).not.toHaveBeenCalledWith(expect.objectContaining({ listening: false }))
    say('Kiro, open Calculator')
    await waitFor(() => expect(sentMessages().map(m => m.message)).toEqual(['open Calculator']))
  })

  it('no live control draws the slashed microphone or the slashed speaker: those say the voice is off', async () => {
    const view = await openSession()
    /** Every slashed microphone or speaker inside a control on the panel. */
    const offInControls = () => [...screen.getByTestId('desktop-agent-panel').querySelectorAll('svg.lucide-mic-off, svg.lucide-volume-off')]
      .filter(glyph => glyph.closest('button'))
    expect(screen.getByTestId('desktop-agent-stop-listening').querySelector('svg.lucide-circle-stop')).not.toBeNull()
    expect(offInControls()).toEqual([])
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    expect(screen.getByTestId('desktop-agent-stop-listening')).toHaveAttribute('data-desktop-agent-slot', 'stop-reading')
    expect(offInControls()).toEqual([])
    act(() => { view.store.dispatch(setVoicePlaying(false)) })
    // A run the session started: its Stop is the square with its word.
    act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running'))
      view.store.dispatch(startServerTurn({ slot: SLOT, epoch: 0 }))
    })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument())
    expect(offInControls()).toEqual([])
  })

  it('between two sentences of a reply, while the next one loads, the stop is still Stop voice and stops only the reply', async () => {
    const view = await openSession()
    act(() => { view.store.dispatch(setVoicePreparing(true)) })
    const stop = within(screen.getByTestId('desktop-agent-voice-row')).getByTestId('desktop-agent-stop-listening')
    expect(stop).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_voice'))
    expect(stop).toHaveAttribute('data-desktop-agent-slot', 'stop-reading')
    fx.stopSpeaking.mockClear()
    bridge.reportState.mockClear()
    fireEvent.click(stop)
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
    act(() => { view.store.dispatch(setVoicePreparing(false)) })
    expect(within(screen.getByTestId('desktop-agent-voice-row')).getByTestId('desktop-agent-stop-listening')).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_listening'))
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening')
    expect(bridge.reportState).not.toHaveBeenCalledWith(expect.objectContaining({ listening: false }))
  })

  it('during a live run, an utterance meant for it steers into its turn and pauses nothing, as a typed steer does', async () => {
    const view = await openSession()
    act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running'))
      view.store.dispatch(startServerTurn({ slot: SLOT, epoch: 0 }))
    })
    say('Kiro, use the blue one')
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sentMessages()[0]).toMatchObject({ message: 'use the blue one', steer: true })
    expect(api.pauseDesktopAgent).not.toHaveBeenCalled()
  })

  /** An utterance meant for the agent steered into a live run's turn, the
   *  chat's answer to that steer held until the returned function gives it;
   *  with *echoed*, the gateway's echo of the steer lands first. */
  async function voiceSteerHeld(echoed: boolean) {
    const view = await openSession()
    let answerSend: (value: Record<string, unknown>) => void = () => {}
    fx.sendTurn.mockImplementation(() => new Promise(resolve => { answerSend = resolve }))
    act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running'))
      view.store.dispatch(startServerTurn({ slot: SLOT, epoch: 0 }))
    })
    say('Kiro, use the blue one')
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    if (echoed) echoSteer(view.store, fx.sendTurn.mock.calls[0][0])
    return async (receipt: Record<string, unknown>) => { await act(async () => { answerSend({ body: {}, ...receipt }) }) }
  }
  const fieldWords = () => (screen.queryByTestId('desktop-agent-field') as HTMLInputElement | null)?.value ?? ''

  it.each([
    ['answered too late', 'response-late'],
    ['lost on its way back', 'transport-error'],
  ])('an utterance steered and %s after the gateway echoed it stays sent: nothing comes back', async (_how, status) => {
    const settle = await voiceSteerHeld(true)
    await settle({ status })
    expect(fieldWords()).toBe('')
    expect(screen.queryByTestId('desktop-agent-unconfirmed')).toBeNull()
    expect(screen.queryByTestId('desktop-agent-error')).toBeNull()
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
  })

  it('an utterance steered and answered too late with no echo comes back into the field with the line', async () => {
    const settle = await voiceSteerHeld(false)
    await settle({ status: 'response-late' })
    expect(await screen.findByTestId('desktop-agent-unconfirmed')).toBeInTheDocument()
    await waitFor(() => expect(fieldWords()).toBe('use the blue one'))
  })

  it('an utterance steered and lost on its way back with no echo comes back into the field with the error', async () => {
    const settle = await voiceSteerHeld(false)
    await settle({ status: 'transport-error' })
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    await waitFor(() => expect(fieldWords()).toBe('use the blue one'))
  })

  /** The panel's document going away, as a reload makes it, and what it parked. */
  const reload = () => {
    act(() => { window.dispatchEvent(new Event('pagehide')) })
    return localStorage.getItem(UNSENT_WORDS_STORAGE_KEY)
  }

  it('a reload partway through an utterance parks nothing of it: nothing has judged it yet', async () => {
    await openSession()
    act(() => fx.host?.setInput('Tell Kiro Crew to open Mail'))
    expect(reload()).toBeNull()
    expect(field()).toHaveValue('Tell Kiro Crew to open Mail')
  })

  it('a reload partway through an utterance parks the words typed before it, and only those', async () => {
    mount(state('idle'))
    await ready()
    type('the quarterly report')
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(fx.startVoice).toHaveBeenCalledWith({ duplex: true, silent: false, wanted: expect.any(Function) }))
    act(() => fx.host?.setInput('the quarterly report and tell Kiro Crew'))
    expect(reload()).toBe('the quarterly report')
  })

  it('a reload partway through an utterance parks the words a failed send handed back during it', async () => {
    const settle = await voiceSteerHeld(false)
    act(() => fx.host?.setInput('um the red'))
    await settle({ status: 'transport-error' })
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    expect(reload()).toBe('use the blue one')
  })

  it('a reload parks the phrases that ended and were not sent, in the order they were said: behind a request on its way, or behind an approval', async () => {
    const first = await openSession()
    vi.spyOn(api, 'askDesktopAgent').mockImplementation(() => new Promise(() => {}))
    say('open Notes')
    await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledTimes(1))
    say('and Mail')
    say('no, Calendar')
    expect(reload()).toBe('open Notes and Mail no, Calendar')
    first.unmount()
    resetDesktopAgentPageCase()
    localStorage.removeItem(UNSENT_WORDS_STORAGE_KEY)
    const { view } = await overACard('use the blue one', 'and close it')
    expect(reload()).toBe('use the blue one and close it')
    view.unmount()
    // The next document takes them once.
    mount(state('idle'))
    await ready()
    expect(field()).toHaveValue('use the blue one and close it')
    expect(localStorage.getItem(UNSENT_WORDS_STORAGE_KEY)).toBeNull()
  })

  it.each(['request', 'steer'])('a reload parks no phrase that was posted, and the one the gateway refused for now: %s', async how => {
    fx.sendTurn.mockImplementation(() => new Promise(() => {}))
    const view = await openSession()
    if (how === 'steer') act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running'))
      view.store.dispatch(startServerTurn({ slot: SLOT, epoch: 0 }))
    })
    say('open Notes')
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    say('and Mail')
    const { onOut } = fx.sendTurn.mock.calls[0][0] as { onOut: (out: boolean) => void }
    onOut(true)
    expect(reload()).toBe('and Mail')
    onOut(false)
    expect(reload()).toBe('open Notes and Mail')
  })

  it('with no session, a reload parks what dictation wrote, the person\'s own words to the field', async () => {
    fx.streaming = false
    mount(state('idle'))
    await ready()
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(fx.startVoice).toHaveBeenCalledWith({ wanted: expect.any(Function) }))
    act(() => fx.host?.setInput('open my mail'))
    expect(reload()).toBe('open my mail')
  })

  /** A session open on an idle panel, with an utterance's request held at
   *  *wait* (the shell's live answer, the summon or `ask`); resolves the call
   *  that answers it. Held at the shell, the summon never answers: words that
   *  come back come back without waiting on it. */
  async function requestWaitingOn(wait: 'shell' | 'summon' | 'ask') {
    let answer: () => void = () => {}
    if (wait === 'shell') vi.spyOn(api, 'summonDesktopAgent').mockImplementation(() => new Promise(() => { calls.push('summon') }))
    if (wait === 'summon') {
      vi.spyOn(api, 'summonDesktopAgent').mockImplementation(() => new Promise(resolve => {
        calls.push('summon')
        answer = () => resolve({ front_app: null })
      }))
    }
    const view = await openSession()
    if (wait === 'shell') {
      const held: ((took: boolean) => void)[] = []
      bridge.reportState.mockImplementation((report: { live: boolean }) => (report.live ? new Promise<boolean>(resolve => { held.push(resolve) }) : Promise.resolve(true)))
      answer = () => { for (const take of held) take(true) }
    }
    if (wait === 'ask') {
      vi.spyOn(api, 'askDesktopAgent').mockImplementation(() => new Promise(resolve => {
        calls.push('ask')
        answer = () => resolve({ ok: true, slot: SLOT, session_key: 'session-1', stops: 0 })
      }))
    }
    say('Kiro, open Calculator')
    if (wait === 'shell') await waitFor(() => expect(bridge.reportState).toHaveBeenCalledWith(expect.objectContaining({ live: true, listening: true, tray: 'mic' })))
    if (wait === 'ask') await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledTimes(1))
    if (wait === 'summon') await waitFor(() => expect(fx.sendTurn).not.toHaveBeenCalled())
    return { view, answer: () => answer() }
  }

  const sessionEnds: [string, () => Promise<void>][] = [
    // During a send the shortcut is a Stop; two Escapes are the person's end.
    ['two Escapes', async () => { escape(); escape() }],
    ['the panel window hidden, as at a screen lock', async () => { act(() => panelHidden()) }],
  ]

  const beforeAsk = sessionEnds.flatMap(([name, end]) => (['shell', 'summon'] as const).map(wait => [name, wait, end] as const))
  it.each(beforeAsk)('%s while an utterance\'s request waits on the %s sends nothing, and the words come back into the field', async (_end, wait, end) => {
    const { answer } = await requestWaitingOn(wait)
    await end()
    await act(async () => { answer() })
    await waitFor(() => expect(field().value).toBe('open Calculator'))
    expect(api.askDesktopAgent).not.toHaveBeenCalled()
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })

  it.each(sessionEnds)('%s while an utterance\'s ask is out sends nothing, has no run to stop, and puts the words back', async (_end, end) => {
    const { answer } = await requestWaitingOn('ask')
    await end()
    await act(async () => { answer() })
    await waitFor(() => expect(field().value).toBe('open Calculator'))
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })

  it('a Stop and then a screen lock while an utterance\'s ask is out send one stop, not two', async () => {
    const { answer } = await requestWaitingOn('ask')
    await act(async () => { fireEvent.click(screen.getByTestId('desktop-agent-stop')) })
    act(() => panelHidden())
    await act(async () => { answer() })
    expect(fx.sendTurn).not.toHaveBeenCalled()
    expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1)
  })

  it('a Stop while an utterance\'s ask is out sends nothing, and the words come back into the field', async () => {
    await openSession()
    let answerAsk: (value: { ok: true; slot: string; session_key: string }) => void = () => {}
    vi.spyOn(api, 'askDesktopAgent').mockImplementation(() => new Promise(resolve => { calls.push('ask'); answerAsk = resolve }))
    say('Kiro, open Calculator')
    await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledTimes(1))
    await act(async () => { fireEvent.click(screen.getByTestId('desktop-agent-stop')) })
    await act(async () => { answerAsk({ ok: true, slot: SLOT, session_key: 'session-1', stops: 0 }) })
    expect(fx.sendTurn).not.toHaveBeenCalled()
    expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(field().value).toBe('open Calculator'))
  })

  it('a paused run reads Paused, not Listening, while the capture runs on', async () => {
    const view = await openSession()
    act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running'))
      view.store.dispatch(startServerTurn({ slot: SLOT, epoch: 0 }))
    })
    const status = screen.getByTestId('desktop-agent-status')
    await waitFor(() => expect(status).toHaveTextContent(i18nT('desktopAgent.panel.status_working_in', { app: 'Calculator' })))
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('paused')) })
    await waitFor(() => expect(status).toHaveTextContent(i18nT('desktopAgent.panel.status_paused')))
    expect(screen.getByTestId('desktop-agent-now')).toHaveTextContent(i18nT('desktopAgent.panel.status_paused'))
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'paused')
  })

  it('with the island open over a run, two Escapes close it too, and the next one closes the island', async () => {
    const view = await openSession()
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await viewIs('island')
    escape()
    expect(fx.cancelVoice).not.toHaveBeenCalled()
    expect(panel()).toHaveAttribute('data-view', 'island')
    escape()
    expect(fx.cancelVoice).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: true, listening: false })))
    expect(panel()).toHaveAttribute('data-view', 'island')
    escape()
    await viewIs('island')
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
  })

  /** The shortcut on an idle panel, with macOS's microphone answer held;
   *  returns the call that gives it. */
  async function shortcutWithMicOut() {
    let answerMic: (status: DesktopAgentMicStatus) => void = () => {}
    bridge.getMicStatus.mockImplementation(() => new Promise(resolve => { answerMic = resolve }))
    mount(state('idle'))
    await ready()
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(bridge.getMicStatus).toHaveBeenCalledTimes(1))
    return (status: DesktopAgentMicStatus) => answerMic(status)
  }

  it('a switch to typing while macOS answers for the microphone opens no session', async () => {
    const answerMic = await shortcutWithMicOut()
    commandD()
    await act(async () => { answerMic('granted') })
    expect(fx.startVoice).not.toHaveBeenCalled()
    expect(screen.getByTestId('desktop-agent-mode')).toHaveAttribute('data-mode', 'typing')
    expect(bridge.reportState).not.toHaveBeenCalledWith(expect.objectContaining({ live: false, listening: true }))
  })

  it('an Escape that hid the panel while macOS answers for the microphone opens no session', async () => {
    const answerMic = await shortcutWithMicOut()
    escape()
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
    await act(async () => { answerMic('granted') })
    expect(fx.startVoice).not.toHaveBeenCalled()
    expect(bridge.reportState).not.toHaveBeenCalledWith(expect.objectContaining({ live: false, listening: true }))
  })

  it('the panel window hidden, whatever hid it, closes it and releases the microphone', async () => {
    await openSession()
    await waitFor(() => expect(bridge.onPanelHidden).toHaveBeenCalled())
    act(() => { fx.host?.setInput('did you see') })
    act(() => panelHidden())
    expect(fx.cancelVoice).toHaveBeenCalledTimes(1)
    expect(field().value).toBe('')
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false })))
    expect(fx.startVoice).toHaveBeenCalledTimes(1)
    expect(fx.sendTurn).not.toHaveBeenCalled()
    // The shell hid it: the panel asks for no hide of its own.
    expect(bridge.hidePanel).not.toHaveBeenCalled()
  })

  it('the panel window hidden while macOS answers for the microphone opens no session', async () => {
    const answerMic = await shortcutWithMicOut()
    await waitFor(() => expect(bridge.onPanelHidden).toHaveBeenCalled())
    act(() => panelHidden())
    await act(async () => { answerMic('granted') })
    expect(fx.startVoice).not.toHaveBeenCalled()
    expect(bridge.reportState).not.toHaveBeenCalledWith(expect.objectContaining({ live: false, listening: true }))
  })

  it('the panel window hidden stops a plain capture as a draft', async () => {
    fx.streaming = false
    mount(state('idle'))
    await ready()
    await waitFor(() => expect(bridge.onPanelHidden).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: true })))
    act(() => panelHidden())
    expect(fx.stopVoice).toHaveBeenCalledTimes(1)
    expect(fx.stopVoice).toHaveBeenLastCalledWith(undefined)
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false })))
  })

  // `voicePlaying` is false between two sentences while the next one loads.
  it.each([
    ['plays', true],
    ['is between two sentences', false],
  ])('the panel window hidden while a session\'s reply %s stops the reply once and closes the session', async (_when, playing) => {
    const view = await openSession()
    await waitFor(() => expect(bridge.onPanelHidden).toHaveBeenCalled())
    act(() => { view.store.dispatch(setVoicePlaying(playing)) })
    fx.stopSpeaking.mockClear()
    act(() => panelHidden())
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
    expect(fx.cancelVoice).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false })))
  })

  it('the panel window hidden while macOS answers for a session\'s microphone stops a reply read aloud', async () => {
    await shortcutWithMicOut()
    await waitFor(() => expect(bridge.onPanelHidden).toHaveBeenCalled())
    fx.stopSpeaking.mockClear()
    act(() => panelHidden())
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
  })

  it('the panel window hidden after macOS refused the microphone, with no session, leaves a reply read aloud playing', async () => {
    bridge.getMicStatus.mockResolvedValue('denied')
    const view = mount(state('idle'))
    await ready()
    await waitFor(() => expect(bridge.onPanelHidden).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(bridge.getMicStatus).toHaveBeenCalledTimes(1))
    await act(async () => { await Promise.resolve() })
    expect(fx.startVoice).not.toHaveBeenCalled()
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    fx.stopSpeaking.mockClear()
    act(() => panelHidden())
    expect(fx.stopSpeaking).not.toHaveBeenCalled()
  })

  it('the panel window hidden with no session leaves a reply read aloud playing', async () => {
    const view = mount(state('idle'))
    await ready()
    await waitFor(() => expect(bridge.onPanelHidden).toHaveBeenCalled())
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    fx.stopSpeaking.mockClear()
    act(() => panelHidden())
    expect(fx.stopSpeaking).not.toHaveBeenCalled()
    expect(fx.stopVoice).not.toHaveBeenCalled()
    expect(fx.cancelVoice).not.toHaveBeenCalled()
  })

  it('the panel hidden by the person\'s menu with a reply read aloud and no session leaves the reply playing', async () => {
    const view = mount(state('running'))
    await viewIs('island')
    await waitFor(() => expect(bridge.onPanelHidden).toHaveBeenCalled())
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      act(() => {
        view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
        view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
        view.store.dispatch(setVoicePlaying(true))
        view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } })
      })
      fx.stopSpeaking.mockClear()
      act(() => { vi.advanceTimersByTime(60_000) })
      expect(bridge.hidePanel).not.toHaveBeenCalled()
      act(() => panelHidden())
    } finally {
      vi.useRealTimers()
    }
    expect(fx.stopSpeaking).not.toHaveBeenCalled()
  })

  /** The check a start asks after each wait as it opens: the *n*th start's. */
  const startWanted = (n = 0) => (fx.startVoice.mock.calls[n][0] as { wanted: () => boolean }).wanted

  it('the panel window hidden while a session start opens the microphone leaves that start unwanted', async () => {
    await openSession()
    await waitFor(() => expect(bridge.onPanelHidden).toHaveBeenCalled())
    const wanted = startWanted()
    expect(wanted()).toBe(true)
    act(() => panelHidden())
    expect(wanted()).toBe(false)
  })

  it('the panel window hidden while a plain capture opens the microphone leaves that start unwanted, also after the next listen', async () => {
    fx.streaming = false
    mount(state('idle'))
    await ready()
    await waitFor(() => expect(bridge.onPanelHidden).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(fx.startVoice).toHaveBeenCalledTimes(1))
    const wanted = startWanted()
    expect(wanted()).toBe(true)
    act(() => panelHidden())
    expect(wanted()).toBe(false)
    act(() => shortcut())
    await waitFor(() => expect(fx.startVoice).toHaveBeenCalledTimes(2))
    expect(wanted()).toBe(false)
    expect(startWanted(1)()).toBe(true)
  })

  it('a Stop the shell sent while a plain capture opens the microphone leaves that start unwanted', async () => {
    fx.streaming = false
    mount(state('idle'))
    await ready()
    await waitFor(() => expect(bridge.onShellStop).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(fx.startVoice).toHaveBeenCalledTimes(1))
    const wanted = startWanted()
    act(() => shellStop())
    expect(wanted()).toBe(false)
  })

  it('one Escape keeps it, two in a row close it, and a third hides the idle panel', async () => {
    await openSession()
    escape()
    expect(fx.stopVoice).not.toHaveBeenCalled()
    expect(bridge.hidePanel).not.toHaveBeenCalled()
    escape()
    expect(fx.cancelVoice).toHaveBeenCalledTimes(1)
    expect(bridge.hidePanel).not.toHaveBeenCalled()
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false })))
    escape()
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
  })

  it('a held Escape is one press: its repeats neither close the session nor hide the panel', async () => {
    await openSession()
    escape()
    for (let n = 0; n < 5; n++) press({ key: 'Escape', code: 'Escape', repeat: true })
    expect(fx.cancelVoice).not.toHaveBeenCalled()
    expect(fx.stopVoice).not.toHaveBeenCalled()
    expect(bridge.hidePanel).not.toHaveBeenCalled()
    // A second press of its own still closes it, and that press held hides nothing.
    escape()
    expect(fx.cancelVoice).toHaveBeenCalledTimes(1)
    for (let n = 0; n < 5; n++) press({ key: 'Escape', code: 'Escape', repeat: true })
    expect(bridge.hidePanel).not.toHaveBeenCalled()
  })

  it('the shortcut closes it and sends what the capture heard, name and all', async () => {
    await openSession()
    act(() => shortcut())
    expect(fx.stopVoice).toHaveBeenLastCalledWith('send')
    // The release's send reaches the field's own send now.
    say('Kiro, open Calculator')
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sentMessages()[0]).toMatchObject({ message: 'Kiro, open Calculator' })
  })

  describe('the shortcut ends it after a run the person stopped, and the transcript is not over', () => {
    const says = () => screen.getByTestId('desktop-agent-status').textContent
    const ring = () => screen.queryByTestId('desktop-agent-ring')?.dataset.ring
    const stopped = () => ({ ...state('stopped'), run: { state: 'stopped' as const, reason: 'person' as const, target_app: '' } })
    /** Listen, hear *words* and press the shortcut: the capture is over, and what it sends waits. */
    async function sentWith(words: string) {
      const view = await openSession()
      act(() => {
        view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, stopped())
        if (words) fx.host?.setInput(words)
      })
      fx.stopVoice.mockImplementation((intent?: string) => { if (intent === 'send') fx.sendWaits = true })
      act(() => shortcut())
      await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: true, listening: false })))
      return view
    }
    /** The transcript is over, with nothing to send. */
    async function settles() {
      fx.sendWaits = false
      act(() => { fx.setRecording?.(true) })
      act(() => { fx.setRecording?.(false) })
      await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false })))
    }

    it('words it heard read as on their way until they are sent', async () => {
      await sentWith('open Calculator')
      expect(says()).toBe('Sending…')
      expect(ring()).toBe('sending')
      expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'working')
      expect(field().value).toBe('open Calculator')
      // It says so in plain sight, where Send and the switch stand, and once to a screen reader.
      expect(screen.getByTestId('desktop-agent-sending')).toHaveTextContent('Sending…')
      expect(screen.getByTestId('desktop-agent-sending')).toHaveAttribute('aria-hidden', 'true')
      expect(screen.queryByTestId('desktop-agent-send')).toBeNull()
      expect(screen.queryByTestId('desktop-agent-mode')).toBeNull()
      // The end of the words is still to come: Enter does not send the part.
      enter()
      expect(api.askDesktopAgent).not.toHaveBeenCalled()
      let answer: (value: { ok: true; slot: string; session_key: string; stops: number }) => void = () => {}
      vi.spyOn(api, 'askDesktopAgent').mockImplementation(() => new Promise(resolve => { answer = resolve }))
      fx.sendWaits = false
      act(() => { fx.host?.onAutoSubmit() })
      await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledTimes(1))
      // The State still tells of the run before.
      expect(says()).toBe('Sending…')
      expect(ring()).toBe('sending')
      await act(async () => { answer({ ok: true, slot: SLOT, session_key: 'session-1', stops: 0 }) })
      await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
      expect(sentMessages()[0]).toMatchObject({ message: 'open Calculator' })
    })

    it('the icon shows them as going, not as a draft', async () => {
      fx.attends = false
      await sentWith('open Calculator')
      expect(ring()).toBe('sending')
      expect(says()).toBe('Sending…')
      // The microphone's mark may still be on its way out.
      expect(screen.queryAllByTestId('desktop-agent-icon-mark').map(mark => mark.dataset.mark)).not.toContain('draft')
    })

    it('words that are not sent after all stay in the field, and it reads Stopped', async () => {
      await sentWith('open Calculator')
      await settles()
      expect(says()).toBe('Stopped')
      expect(ring()).not.toBe('sending')
      expect(field().value).toBe('open Calculator')
      expect(screen.getByTestId('desktop-agent-send')).toBeInTheDocument()
      expect(screen.queryByTestId('desktop-agent-sending')).toBeNull()
    })

    it('with nothing said it reads Stopped at once', async () => {
      await sentWith('')
      expect(says()).toBe('Stopped')
    })

    it('Stop listening sends nothing and reads Stopped', async () => {
      const view = await openSession()
      act(() => {
        view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, stopped())
        fx.host?.setInput('open Calculator')
      })
      fireEvent.click(screen.getByTestId('desktop-agent-stop-listening'))
      await waitFor(() => expect(says()).toBe('Stopped'))
      expect(ring()).not.toBe('sending')
      expect(fx.sendTurn).not.toHaveBeenCalled()
    })

    it('a run that ended meanwhile says Sending, not its ending', async () => {
      const view = await openSession()
      act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
      await viewIs('island')
      act(() => {
        view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
        view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('Notes is open.') }))
        view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, stopped())
      })
      await waitFor(() => expect(screen.getByTestId('desktop-agent-now')).toHaveTextContent('Stopped'))
      act(() => { fx.host?.setInput('open Calculator') })
      fx.stopVoice.mockImplementation((intent?: string) => { if (intent === 'send') fx.sendWaits = true })
      act(() => shortcut())
      await waitFor(() => expect(screen.getByTestId('desktop-agent-now')).toHaveTextContent('Sending…'))
      expect(ring()).toBe('sending')
      expect(says()).toBe('Sending…')
      expect(screen.getByTestId('desktop-agent-sending')).toBeVisible()
      await settles()
      expect(screen.getByTestId('desktop-agent-now')).toHaveTextContent('Stopped')
      expect(screen.getByTestId('desktop-agent-step-said')).toHaveTextContent('Notes is open.')
    })

    it('a run that was stopped says Sending once to a screen reader', async () => {
      const view = await openSession()
      act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
      await viewIs('island')
      act(() => {
        view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
        view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, stopped())
      })
      await viewIs('island')
      act(() => { fx.host?.setInput('open Calculator') })
      fx.stopVoice.mockImplementation((intent?: string) => { if (intent === 'send') fx.sendWaits = true })
      act(() => shortcut())
      await waitFor(() => expect(says()).toBe('Sending…'))
      expect(screen.getByTestId('desktop-agent-now')).toHaveTextContent('Sending…')
      expect(screen.getByTestId('desktop-agent-now')).toHaveAttribute('aria-hidden', 'true')
    })

    it('a run that answered keeps its reply in view, and the ring says that the words go', async () => {
      const view = await openSession()
      act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
      await viewIs('island')
      act(() => {
        view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
        view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } })
      })
      await waitFor(() => expect(screen.getByTestId('desktop-agent-reply')).toHaveTextContent('It is 4.'))
      act(() => { fx.host?.setInput('open Calculator') })
      fx.stopVoice.mockImplementation((intent?: string) => { if (intent === 'send') fx.sendWaits = true })
      act(() => shortcut())
      await waitFor(() => expect(says()).toBe('Sending…'))
      expect(ring()).toBe('sending')
      expect(screen.getByTestId('desktop-agent-sending')).toBeVisible()
      expect(screen.getByTestId('desktop-agent-reply')).toHaveTextContent('It is 4.')
      expect(screen.getByTestId('desktop-agent-step-said')).toHaveTextContent('Done · It is 4.')
    })
  })

  it('a run that ends while it is open leaves the microphone on the icon, and how it ended once the listening is over', async () => {
    fx.attends = false
    const view = await openSession()
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await viewIs('orb')
    const mark = () => screen.queryByTestId('desktop-agent-icon-mark')?.dataset.mark
    expect(mark()).toBe('mic')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } })
    })
    await waitFor(() => expect(panel()).toHaveAttribute('data-live', 'false'))
    expect(mark()).toBe('mic')
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening')
    expect(bridge.hidePanel).not.toHaveBeenCalled()
    escape()
    escape()
    await waitFor(() => expect(mark()).toBe('done'))
  })

  it('Computer Use turned off closes it', async () => {
    const view = await openSession()
    act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle', { available: false, reason: 'computer_use_off' }))
    })
    await waitFor(() => expect(fx.cancelVoice).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false })))
  })

  it('opens no session while Computer Use is off: the shortcut starts one capture into the field', async () => {
    mount(state('idle', { available: false, reason: 'computer_use_off' }))
    await ready()
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(fx.startVoice).toHaveBeenCalledTimes(1))
    expect(fx.startVoice).toHaveBeenCalledWith({ wanted: expect.any(Function) })
  })

  it('the shortcut during a session also stops a reply being read aloud', async () => {
    const view = await openSession()
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    fx.stopSpeaking.mockClear()
    act(() => shortcut())
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
    expect(fx.stopVoice).toHaveBeenLastCalledWith('send')
  })

  it('two Escapes take the words nothing judged out of the field', async () => {
    await openSession()
    act(() => { fx.host?.setInput('did you see') })
    expect(field().value).toBe('did you see')
    escape()
    escape()
    expect(field().value).toBe('')
  })

  describe('an utterance\'s send answered too late while the person speaks on', () => {
    /** The send answers too late, and the person speaks on while the panel
     *  asks the gateway whether a turn took it; returns the call that answers. */
    async function lateWhileSpeaking() {
      let answerSlots: (rows: unknown) => void = () => {}
      let failSlots: () => void = () => {}
      vi.spyOn(api, 'chatSlots').mockImplementation(() => new Promise((resolve, reject) => {
        answerSlots = resolve
        failSlots = () => reject(new Error('down'))
      }) as never)
      fx.sendTurn.mockImplementation(async () => { calls.push('sendTurn'); return { status: 'response-late', body: {} } })
      await openSession()
      say('Kiro, open Calculator')
      await waitFor(() => expect(api.chatSlots).toHaveBeenCalledTimes(1))
      act(() => { fx.host?.setInput('and then') })
      return { answerSlots: (rows: unknown) => answerSlots(rows), failSlots: () => failSlots() }
    }

    it('a turn took it: its words come back neither at the next end of an utterance nor at the close', async () => {
      const late = await lateWhileSpeaking()
      await act(async () => { late.answerSlots([{ key: SLOT, running: true }]) })
      await waitFor(() => expect(screen.queryByTestId('desktop-agent-unconfirmed')).toBeNull())
      act(() => { fx.host?.onAutoSubmit() })
      expect(field().value).not.toContain('open Calculator')
      escape()
      escape()
      await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ listening: false })))
      expect(fx.cancelVoice).toHaveBeenCalledTimes(1)
      expect(field().value).not.toContain('open Calculator')
    })

    it.each([
      ['no turn took it', (late: Awaited<ReturnType<typeof lateWhileSpeaking>>) => late.answerSlots([{ key: SLOT, running: false }])],
      ['nothing could be read', (late: Awaited<ReturnType<typeof lateWhileSpeaking>>) => late.failSlots()],
    ])('%s: its words come back at the end of the utterance in progress', async (_how, answer) => {
      const late = await lateWhileSpeaking()
      expect(field().value).not.toContain('open Calculator')
      await act(async () => { answer(late) })
      act(() => { fx.host?.onAutoSubmit() })
      await waitFor(() => expect(field().value).toContain('open Calculator'))
    })
  })

  it('the field\'s words sent too late while the person speaks: a turn took them, so they never come back', async () => {
    let answerSlots: (rows: unknown) => void = () => {}
    vi.spyOn(api, 'chatSlots').mockImplementation(() => new Promise(resolve => { answerSlots = resolve }) as never)
    fx.sendTurn.mockImplementation(async () => { calls.push('sendTurn'); return { status: 'response-late', body: {} } })
    await openSession()
    type('open Calculator')
    enter()
    await waitFor(() => expect(api.chatSlots).toHaveBeenCalledTimes(1))
    expect(sentMessages()[0]).toMatchObject({ message: 'open Calculator' })
    act(() => { fx.host?.setInput('and then') })
    await act(async () => { answerSlots([{ key: SLOT, running: true }]) })
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-unconfirmed')).toBeNull())
    act(() => { fx.host?.onAutoSubmit() })
    expect(field().value).not.toContain('open Calculator')
    escape()
    escape()
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ listening: false })))
    expect(field().value).not.toContain('open Calculator')
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
  })

  it('the field\'s words sent too late while the person speaks: no turn took them, so they come back at the end of the utterance', async () => {
    let answerSlots: (rows: unknown) => void = () => {}
    vi.spyOn(api, 'chatSlots').mockImplementation(() => new Promise(resolve => { answerSlots = resolve }) as never)
    fx.sendTurn.mockImplementation(async () => { calls.push('sendTurn'); return { status: 'response-late', body: {} } })
    await openSession()
    type('open Calculator')
    enter()
    await waitFor(() => expect(api.chatSlots).toHaveBeenCalledTimes(1))
    act(() => { fx.host?.setInput('and then') })
    await act(async () => { answerSlots([{ key: SLOT, running: false }]) })
    act(() => { fx.host?.onAutoSubmit() })
    await waitFor(() => expect(field().value).toContain('open Calculator'))
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
  })

  it('a send that fails puts its words back in the field once, and the session goes on', async () => {
    await openSession()
    vi.spyOn(api, 'askDesktopAgent').mockImplementation(async () => { calls.push('ask'); throw new Error('down') })
    say('Kiro, open Calculator')
    await waitFor(() => expect(field().value).toBe('open Calculator'))
    expect(fx.sendTurn).not.toHaveBeenCalled()
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: true })))
  })

  // The fault a microphone that opens with no audio track makes: the next
  // capture's start reports it, or throws it. Listening stopped shows only
  // where no voice error already says why.
  it.each([
    ['reports an error', 'error'],
    ['throws', 'reject'],
  ] as const)('a next capture whose start %s after a run that answered: one notice says it stopped, no retry, and the run still reads Done', async (_how, fails) => {
    const unhandled = vi.fn()
    const pageError = vi.fn()
    process.on('unhandledRejection', unhandled)
    window.addEventListener('error', pageError)
    try {
      const view = await openSession()
      act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
      await viewIs('island')
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
      try {
        act(() => {
          view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
          view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
          view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } })
        })
      } finally {
        vi.useRealTimers()
      }
      fx.startFails = fails
      act(() => { fx.setRecording?.(false) })
      await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false })))
      if (fails === 'error') {
        expect(await screen.findByTestId('desktop-agent-voice-error')).toHaveTextContent(i18nT('hooks.mic.could_not_start_the_microphone'))
        expect(screen.queryByText(i18nT('desktopAgent.panel.listening_ended'))).not.toBeInTheDocument()
      } else {
        expect(await screen.findByText(i18nT('desktopAgent.panel.listening_ended'))).toBeInTheDocument()
        expect(screen.queryByTestId('desktop-agent-voice-error')).toBeNull()
      }
      expect(fx.startVoice).toHaveBeenCalledTimes(2)
      const status = screen.getByTestId('desktop-agent-status')
      expect(status).toHaveTextContent(i18nT('desktopAgent.panel.status_done'))
      expect(status).not.toHaveTextContent(i18nT('desktopAgent.panel.step_not_done'))
      // Node reports a rejection nothing handled once the turn it settled in
      // ends; the next turn of the loop comes after that report.
      await new Promise(resolve => setImmediate(resolve))
      expect(unhandled).not.toHaveBeenCalled()
      expect(pageError).not.toHaveBeenCalled()
    } finally {
      process.off('unhandledRejection', unhandled)
      window.removeEventListener('error', pageError)
    }
  })

  it('a session whose next capture will not start closes and says so, until the next listen', async () => {
    await openSession()
    fx.sttReady = false
    act(() => { fx.setRecording?.(false) })
    expect(await screen.findByText(i18nT('desktopAgent.panel.listening_ended'), {}, { timeout: 5_000 })).toBeInTheDocument()
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false })))
    fx.sttReady = true
    act(() => shortcut())
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: true })))
    expect(screen.queryByText(i18nT('desktopAgent.panel.listening_ended'))).not.toBeInTheDocument()
  })
})
