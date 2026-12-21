/**
 * The hands-free session inside the desktop agent panel: the shortcut opens it,
 * an utterance's end goes to it rather than to the field's send, what it judges
 * meant for the agent is sent (or, during a run, steered into its turn), a
 * Stop, a switch or the session's end made while an answer is out wins, a live run's state is the
 * status while the session listens, Send what you said takes words judged
 * none and a press on the mark only opens it, Escape twice, the shortcut and
 * the panel window hiding close it, and a finished run gives way to the
 * listening pill rather than hiding the panel. The session's own rules are `useHandsFreeSession.test.tsx`'s.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { bridge, calls, commandD, echoSteer, endDesktopAgentPageCase, enter, escape, field, fx, mount, openIsland, panel, panelHidden, press, pressOn, ready, reply, resetDesktopAgentPageCase, sendFailed, shellStop, shortcut, SLOT, state, tool, type, viewIs } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
import { appendSlotMessage, setVoicePlaying, setVoicePreparing, startServerTurn } from '../../store/chatSlice'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { i18nT } from '../../i18n/t'
import { UNSENT_WORDS_STORAGE_KEY } from './useDesktopAgentPanel'
import { _resetSpoken, noteAudible, noteReplyComplete, noteSpoken, noteVoiceIdle } from '../../lib/spokenLines'

beforeEach(() => {
  resetDesktopAgentPageCase()
  // A test may answer the microphone read or a state report itself; each case
  // starts from the bridge's own answers.
  bridge.getMicStatus.mockReset()
  bridge.reportState.mockReset()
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
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: false, listening: true }))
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
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: false, listening: false }))
    expect(field()).toHaveValue('Kuro, tell me about the soul')
    expect(screen.getByTestId('desktop-agent-voice-error')).toHaveTextContent(i18nT(key))
    expect(fx.startVoice).toHaveBeenCalledTimes(1)
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })

  it('while a reply is read aloud the pill says Speaking, and Listening again once it ends', async () => {
    const view = await openSession()
    const listeningWord = i18nT('desktopAgent.panel.status_listening')
    const speakingWord = i18nT('desktopAgent.panel.status_speaking')
    expect(field()).toHaveAttribute('placeholder', listeningWord)
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    expect(field()).toHaveAttribute('placeholder', speakingWord)
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(speakingWord)
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening')
    act(() => { view.store.dispatch(setVoicePlaying(false)) })
    expect(field()).toHaveAttribute('placeholder', listeningWord)
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(listeningWord)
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
  ])('"%s", the name said first, sends "%s" with no addressee check', async (utterance, message) => {
    const addressed = vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    await openSession()
    say(utterance)
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sentMessages()[0]).toMatchObject({ message })
    expect(addressed).not.toHaveBeenCalled()
  })

  it.each([
    ['talk about it to someone else', 'Tell Kiro Crew to open Mail when you get back'],
    ['the name said last', 'open Mail, Kiro'],
  ])('%s goes to the addressee check whole, and its none sends nothing', async (_case, utterance) => {
    const addressed = vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    await openSession()
    say(utterance)
    await waitFor(() => expect(addressed).toHaveBeenCalledWith(utterance, '', false))
    expect(await screen.findByTestId('desktop-agent-take-heard')).toBeInTheDocument()
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })

  it.each([
    ['came once the next utterance had begun, that one goes to the addressee check', true],
    ['came before the next utterance, that one is the question\'s follow-up', false],
  ])('an end the server said %s', async (_case, nextBegan) => {
    const addressed = vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    _resetSpoken()
    try {
      const view = await openSession()
      noteSpoken('Which file should I open?')
      noteReplyComplete()
      act(() => { view.store.dispatch(setVoicePlaying(true)) })
      noteAudible('Which file should I open?')
      noteAudible(null)
      act(() => { view.store.dispatch(setVoicePlaying(false)) })
      act(() => noteVoiceIdle())
      act(() => {
        fx.host?.setInput('let me see')
        fx.host?.onAutoSubmit(nextBegan)
      })
      await waitFor(() => expect(addressed).toHaveBeenCalledTimes(1))
      say('the second one')
      if (nextBegan) {
        await waitFor(() => expect(addressed).toHaveBeenLastCalledWith('the second one', 'Which file should I open?', true))
        expect(fx.sendTurn).not.toHaveBeenCalled()
      } else {
        await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
        expect(sentMessages()[0]).toMatchObject({ message: 'the second one' })
        expect(addressed).toHaveBeenCalledTimes(1)
      }
    } finally {
      _resetSpoken()
    }
  })

  it('speech judged not meant for it sends nothing; Send with its words quoted, in the ghost\'s spot within the time, takes it', async () => {
    const addressed = vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    await openSession()
    say('did you see the game')
    await waitFor(() => expect(addressed).toHaveBeenCalledWith('did you see the game', '', false))
    const take = await screen.findByTestId('desktop-agent-take-heard')
    // One control: Send and the words a press sends, shown, are its name and
    // its tooltip, so the person reads what they would send.
    const name = i18nT('desktopAgent.panel.take_heard_words', { words: 'did you see the game' })
    expect(name).toContain('did you see the game')
    expect(take).toHaveAccessibleName(name)
    expect(take).toHaveAttribute('title', name)
    const shown = within(take).getByTestId('desktop-agent-take-heard-words')
    expect(shown).toHaveTextContent(name)
    expect(shown).toHaveClass('truncate')
    expect(take.tagName).toBe('BUTTON')
    // Not sent, said before the quote, and a line that runs down while the
    // words are kept: both for the eye only, the name stays the action.
    expect(within(take).getByTestId('desktop-agent-take-heard-held')).toHaveTextContent(i18nT('desktopAgent.panel.not_sent'))
    expect(within(take).getByTestId('desktop-agent-take-heard-held')).toHaveAttribute('aria-hidden', 'true')
    expect(within(take).getByTestId('desktop-agent-take-heard-expiry')).toHaveAttribute('aria-hidden', 'true')
    expect(screen.getByTestId('desktop-agent-ghost-pulse')).toHaveAttribute('data-pulse', '1')
    expect(fx.sendTurn).not.toHaveBeenCalled()
    fireEvent.click(take)
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sentMessages()[0]).toMatchObject({ message: 'did you see the game' })
    expect(screen.queryByTestId('desktop-agent-take-heard')).toBeNull()
  })

  it('on the pill, Send what you said takes Send\'s place, so the row gains no control, and sends the kept words, not the field\'s', async () => {
    vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    await openSession()
    say('did you see the game')
    const row = screen.getByTestId('desktop-agent-field-row')
    await within(row).findByTestId('desktop-agent-take-heard')
    // Words in the field while they are kept: the next utterance's, here.
    act(() => { fx.host?.setInput('open Notes') })
    expect(field()).toHaveValue('open Notes')
    expect(within(row).queryByTestId('desktop-agent-send')).toBeNull()
    expect(within(row).getAllByRole('button').map(b => b.dataset.testid)).toEqual(['desktop-agent-take-heard', 'desktop-agent-stop-listening'])
    fireEvent.click(within(row).getByTestId('desktop-agent-take-heard'))
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sentMessages()[0]).toMatchObject({ message: 'did you see the game' })
  })

  it('on the opened island, Send what you said is the run row\'s ghost, and its press takes the words', async () => {
    vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    const view = await openSession()
    act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running'))
      view.store.dispatch(startServerTurn({ slot: SLOT, epoch: 0 }))
    })
    await openIsland()
    say('did you see the game')
    const row = screen.getByTestId('desktop-agent-run-row')
    const take = await within(row).findByTestId('desktop-agent-take-heard')
    expect(within(row).queryByTestId('desktop-agent-collapse')).toBeNull()
    fireEvent.click(take)
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sentMessages()[0]).toMatchObject({ message: 'did you see the game', steer: true })
    expect(screen.queryByTestId('desktop-agent-take-heard')).toBeNull()
  })

  it.each([['word', 'desktop-agent-chip-word'], ['caption', 'desktop-agent-caption']])('while words are kept, a press on the mark\'s %s opens the island and takes nothing', async (_part, target) => {
    vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    const view = await openSession()
    act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running'))
      view.store.dispatch(startServerTurn({ slot: SLOT, epoch: 0 }))
    })
    await viewIs('mark')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') })) })
    await screen.findByTestId('desktop-agent-caption')
    say('did you see the game')
    await screen.findByTestId('desktop-agent-take-heard')
    pressOn(screen.getByTestId(target))
    await viewIs('island')
    expect(fx.sendTurn).not.toHaveBeenCalled()
    // The words are still kept, for Send what you said alone.
    expect(within(screen.getByTestId('desktop-agent-run-row')).getByTestId('desktop-agent-take-heard')).toBeInTheDocument()
  })

  it('while words are kept on the mark, the working ghost rests in Send what you said instead of floating', async () => {
    vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    const view = await openSession()
    act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running'))
      view.store.dispatch(startServerTurn({ slot: SLOT, epoch: 0 }))
    })
    await viewIs('mark')
    expect(screen.getByTestId('desktop-agent-ghost-float')).toBeInTheDocument()
    say('did you see the game')
    await screen.findByTestId('desktop-agent-take-heard')
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'working')
    expect(screen.queryByTestId('desktop-agent-ghost-float')).toBeNull()
  })

  it('while it listens, Stop listening takes the switch\'s place; it ends the session and any reply still to come, sends nothing, and the switch is back, still voice', async () => {
    await openSession()
    const row = screen.getByTestId('desktop-agent-field-row')
    const stopListening = within(row).getByTestId('desktop-agent-stop-listening')
    expect(stopListening).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_listening'))
    expect(stopListening).toHaveAttribute('title', i18nT('desktopAgent.panel.stop_listening'))
    // Only the icon shows: the name is folded away until a reply is read aloud.
    expect(within(stopListening).getByTestId('desktop-agent-stop-name')).toHaveAttribute('data-shown', 'false')
    expect(within(stopListening).getByTestId('desktop-agent-stop-name')).toHaveClass('max-w-0', 'opacity-0')
    expect(within(row).queryByTestId('desktop-agent-mode')).toBeNull()
    fx.stopSpeaking.mockClear()
    fireEvent.click(stopListening)
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: false, listening: false }))
    // Nothing plays or loads, but the reply may still be on its way: its
    // sentences would be read aloud after the session ended.
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('desktop-agent-stop-listening')).toBeNull()
    expect(screen.getByTestId('desktop-agent-mode')).toHaveAttribute('data-mode', 'voice')
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })

  it('while a reply is read aloud the same stop is Stop voice, said next to its icon: it stops only the reply, and the session listens on', async () => {
    const view = await openSession()
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    const row = screen.getByTestId('desktop-agent-field-row')
    const stopVoice = within(row).getByTestId('desktop-agent-stop-listening')
    expect(stopVoice).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_voice'))
    expect(stopVoice).toHaveAttribute('title', i18nT('desktopAgent.panel.stop_voice'))
    expect(stopVoice.querySelector('.lucide-circle-stop')).not.toBeNull()
    const name = within(stopVoice).getByTestId('desktop-agent-stop-name')
    expect(name).toHaveTextContent(i18nT('desktopAgent.panel.stop_voice'))
    expect(name).toHaveAttribute('data-shown', 'true')
    expect(name).toHaveClass('opacity-100')
    expect(name).not.toHaveClass('max-w-0')
    // The reply ends: the stop is Stop listening again and folds its name away.
    act(() => { view.store.dispatch(setVoicePlaying(false)) })
    expect(stopVoice).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_listening'))
    expect(name).toHaveAttribute('data-shown', 'false')
    expect(name).toHaveClass('max-w-0', 'opacity-0')
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    expect(name).toHaveAttribute('data-shown', 'true')
    expect(within(row).getAllByRole('button').map(b => b.dataset.testid)).toEqual(['desktop-agent-stop-listening'])
    fx.stopSpeaking.mockClear()
    bridge.reportState.mockClear()
    fireEvent.click(stopVoice)
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
    // The reply stops; the stop is Stop listening again, and the session listens.
    act(() => { view.store.dispatch(setVoicePlaying(false)) })
    expect(stopVoice).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_listening'))
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening')
    expect(bridge.reportState).not.toHaveBeenCalledWith(expect.objectContaining({ listening: false }))
    say('Kiro, open Calculator')
    await waitFor(() => expect(sentMessages().map(m => m.message)).toEqual(['open Calculator']))
  })

  it('between two sentences of a reply, while the next one loads, the stop is still Stop voice and stops only the reply', async () => {
    const view = await openSession()
    act(() => { view.store.dispatch(setVoicePreparing(true)) })
    const stop = within(screen.getByTestId('desktop-agent-field-row')).getByTestId('desktop-agent-stop-listening')
    expect(stop).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_voice'))
    expect(within(stop).getByTestId('desktop-agent-stop-name')).toHaveAttribute('data-shown', 'true')
    fx.stopSpeaking.mockClear()
    bridge.reportState.mockClear()
    fireEvent.click(stop)
    expect(fx.stopSpeaking).toHaveBeenCalledTimes(1)
    act(() => { view.store.dispatch(setVoicePreparing(false)) })
    expect(stop).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_listening'))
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
        answer = () => resolve({ ok: true, slot: SLOT, session_key: 'session-1' })
      }))
    }
    say('Kiro, open Calculator')
    if (wait === 'shell') await waitFor(() => expect(bridge.reportState).toHaveBeenCalledWith({ live: true, listening: true }))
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

  it.each(sessionEnds)('%s while an utterance\'s ask is out sends nothing, releases the hold ask set going, and puts the words back', async (_end, end) => {
    const { answer } = await requestWaitingOn('ask')
    await end()
    await act(async () => { answer() })
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    expect(fx.sendTurn).not.toHaveBeenCalled()
    await waitFor(() => expect(field().value).toBe('open Calculator'))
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
    await act(async () => { answerAsk({ ok: true, slot: SLOT, session_key: 'session-1' }) })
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
    expect(screen.getByTestId('desktop-agent-chip-word')).toHaveTextContent(i18nT('desktopAgent.panel.status_paused'))
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'paused')
  })

  it('with the island open over a run, two Escapes close it too, and the next one closes the island', async () => {
    const view = await openSession()
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await openIsland()
    escape()
    expect(fx.cancelVoice).not.toHaveBeenCalled()
    expect(panel()).toHaveAttribute('data-view', 'island')
    escape()
    expect(fx.cancelVoice).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: true, listening: false }))
    expect(panel()).toHaveAttribute('data-view', 'island')
    escape()
    await viewIs('mark')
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
    expect(bridge.reportState).not.toHaveBeenCalledWith({ live: false, listening: true })
  })

  it('an Escape that hid the panel while macOS answers for the microphone opens no session', async () => {
    const answerMic = await shortcutWithMicOut()
    escape()
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
    await act(async () => { answerMic('granted') })
    expect(fx.startVoice).not.toHaveBeenCalled()
    expect(bridge.reportState).not.toHaveBeenCalledWith({ live: false, listening: true })
  })

  it('the panel window hidden, whatever hid it, closes it and releases the microphone', async () => {
    await openSession()
    await waitFor(() => expect(bridge.onPanelHidden).toHaveBeenCalled())
    act(() => { fx.host?.setInput('did you see') })
    act(() => panelHidden())
    expect(fx.cancelVoice).toHaveBeenCalledTimes(1)
    expect(field().value).toBe('')
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: false, listening: false }))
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
    expect(bridge.reportState).not.toHaveBeenCalledWith({ live: false, listening: true })
  })

  it('the panel window hidden stops a plain capture as a draft', async () => {
    fx.streaming = false
    mount(state('idle'))
    await ready()
    await waitFor(() => expect(bridge.onPanelHidden).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: false, listening: true }))
    act(() => panelHidden())
    expect(fx.stopVoice).toHaveBeenCalledTimes(1)
    expect(fx.stopVoice).toHaveBeenLastCalledWith(undefined)
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: false, listening: false }))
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
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: false, listening: false }))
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

  it('a finished run\'s mark fading with a reply read aloud and no session leaves the reply playing', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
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
      act(() => { vi.advanceTimersByTime(8_000) })
      act(() => { vi.advanceTimersByTime(300) })
      expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
      // The shell's own hide event follows the panel's hide.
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
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: false, listening: false }))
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

  it('a run that ends while it is open gives way to the listening pill and keeps the panel up', async () => {
    const view = await openSession()
    act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running'))
    })
    await waitFor(() => expect(panel()).toHaveAttribute('data-view', 'mark'))
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      act(() => {
        view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
        view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
        view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } })
      })
      act(() => { vi.advanceTimersByTime(8_000) })
      act(() => { vi.advanceTimersByTime(300) })
      expect(bridge.hidePanel).not.toHaveBeenCalled()
      expect(panel()).toHaveAttribute('data-view', 'pill')
      expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening')
    } finally {
      vi.useRealTimers()
    }
  })

  it('Computer Use turned off closes it', async () => {
    const view = await openSession()
    act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle', { available: false, reason: 'computer_use_off' }))
    })
    await waitFor(() => expect(fx.cancelVoice).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: false, listening: false }))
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
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: false, listening: true }))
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
      await viewIs('mark')
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
      try {
        act(() => {
          view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
          view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
          view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } })
        })
        act(() => { vi.advanceTimersByTime(8_000) })
        act(() => { vi.advanceTimersByTime(300) })
      } finally {
        vi.useRealTimers()
      }
      expect(panel()).toHaveAttribute('data-view', 'pill')
      fx.startFails = fails
      act(() => { fx.setRecording?.(false) })
      await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: false, listening: false }))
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
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: false, listening: false }))
    fx.sttReady = true
    act(() => shortcut())
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: false, listening: true }))
    expect(screen.queryByText(i18nT('desktopAgent.panel.listening_ended'))).not.toBeInTheDocument()
  })
})
