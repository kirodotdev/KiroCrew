/**
 * The Ask app's click on the desktop agent panel (`desktop-agent:summon`, the
 * shell's answer to `kirocrew://ask`). Any program on the Mac can open that
 * link, so it records the summon and puts the keys in the field in either
 * input mode: it never opens the microphone (whose endpointing sends what it
 * heard), never sends and never stops. The shortcut, the person's own key,
 * keeps its meanings, which are `DesktopAgentPage.test.tsx`'s. And the app
 * every request names, whichever way the person came to it.
 */
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { bridge, calls, endDesktopAgentPageCase, enter, field, fx, installBridge, mount, ready, resetDesktopAgentPageCase, shortcut, SLOT, state, summon, type, viewIs, windowKeys } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
import { startServerTurn, syncSlotRunningFromServer } from '../../store/chatSlice'
import { INPUT_MODE_STORAGE_KEY } from './useDesktopAgentPanel'

beforeEach(() => {
  resetDesktopAgentPageCase()
})

afterEach(() => {
  endDesktopAgentPageCase()
})

describe('desktop agent panel: the Ask app', () => {
  it('idle in voice mode: records the summon and focuses the field, and never listens', async () => {
    mount(state('idle'))
    await waitFor(() => expect(bridge.onSummon).toHaveBeenCalled())
    act(() => summon())
    await waitFor(() => expect(document.activeElement).toBe(field()))
    // A listen starts by reading the microphone's status, in the same call.
    expect(bridge.getMicStatus).not.toHaveBeenCalled()
    expect(calls).toEqual(['summon'])
    expect(fx.startVoice).not.toHaveBeenCalled()
    expect(bridge.claimMic).not.toHaveBeenCalled()
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })

  it('the shortcut, unlike the link, still listens in voice mode', async () => {
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(bridge.claimMic).toHaveBeenCalledTimes(1))
    expect(calls).toEqual(['summon', 'startVoice', 'claimMic'])
  })

  it('idle in typing mode: records the summon and focuses the field', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    mount(state('idle'))
    await waitFor(() => expect(bridge.onSummon).toHaveBeenCalled())
    act(() => summon())
    await waitFor(() => expect(document.activeElement).toBe(field()))
    expect(calls).toEqual(['summon'])
    expect(fx.startVoice).not.toHaveBeenCalled()
  })

  it('listening: keeps listening and sends nothing', async () => {
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: true })))
    act(() => summon())
    expect(fx.stopVoice).not.toHaveBeenCalled()
    expect(api.summonDesktopAgent).toHaveBeenCalledTimes(1)
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })

  it('live: never stops the run', async () => {
    mount(state('running'))
    await screen.findByTestId('desktop-agent-stop')
    await act(async () => { summon() })
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    expect(api.summonDesktopAgent).not.toHaveBeenCalled()
    expect(fx.startVoice).not.toHaveBeenCalled()
  })
})

/**
 * Every way into a request, after the person went to another app or not. The
 * request's summon names the app in front as it is asked, so one made before
 * the person left, or before the agent's own turn, is not used again.
 */
describe('desktop agent panel: the app a request names', () => {
  /** The keys go to another app, and come back when the person does. */
  const leaves = () => act(() => {
    windowKeys.here = false
    fireEvent.blur(field(), { relatedTarget: null })
    window.dispatchEvent(new Event('blur'))
  })
  const comesBack = () => act(() => {
    windowKeys.here = true
    window.dispatchEvent(new Event('focus'))
  })
  /** What a request made as *how* says calls, from now on or from *from*. */
  async function asks(how: () => void, from = calls.length) {
    act(how)
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalled())
    return calls.slice(from)
  }
  const types = () => { type('close this window'); enter() }
  async function summonedPanel(mode: 'typing' | 'voice' = 'typing') {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, mode)
    const view = mount(state('idle'))
    await ready()
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(calls).toContain('summon'))
    return view
  }

  it('a person who has not left the panel: the summon that opened it, once', async () => {
    await summonedPanel()
    expect(await asks(types)).toEqual(['ask', 'sendTurn'])
  })

  it.each([
    ['a press', (orb: HTMLElement) => { fireEvent.click(orb, { detail: 1 }) }],
    ['a key', (orb: HTMLElement) => { orb.focus(); fireEvent.click(orb, { detail: 0 }) }],
  ])('back through %s on the orb the panel folded to: the app they went to', async (_how, opens) => {
    fx.attends = false
    await summonedPanel()
    leaves()
    await viewIs('orb')
    const from = calls.length
    comesBack()
    act(() => { opens(screen.getByTestId('desktop-agent-orb')) })
    await viewIs('pill')
    expect(document.activeElement).toBe(field())
    expect(await asks(types, from)).toEqual(['summon', 'ask', 'sendTurn'])
  })

  it('a person who goes to another app while the shell answers the send: still the app it was sent over', async () => {
    const answers: ((took: boolean) => void)[] = []
    installBridge('granted', report => (report.live ? new Promise<boolean>(resolve => { answers.push(resolve) }) : Promise.resolve(true)))
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    mount(state('idle'))
    await waitFor(() => expect(bridge.onSummon).toHaveBeenCalled())
    act(() => summon())
    await waitFor(() => expect(document.activeElement).toBe(field()))
    type('close this window')
    enter()
    await waitFor(() => expect(bridge.reportState).toHaveBeenCalledWith(expect.objectContaining({ live: true })))
    fireEvent.blur(window)
    await act(async () => { for (const answer of answers) answer(true) })
    await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledTimes(1))
    expect(api.summonDesktopAgent).toHaveBeenCalledTimes(1)
  })

  it('a panel a summon opened without the keys: the app they went to before the click that gave it them', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    mount(state('idle'))
    await waitFor(() => expect(bridge.onSummon).toHaveBeenCalled())
    windowKeys.here = false
    act(() => summon())
    await waitFor(() => expect(calls).toContain('summon'))
    // No blur tells the panel of another app: it never had the keys.
    const from = calls.length
    comesBack()
    expect(await asks(types, from)).toEqual(['summon', 'ask', 'sendTurn'])
  })

  it('Enter before the window took the panel\'s first size sends nothing: nobody saw the words in its field yet', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    fx.placed = false
    const view = mount(state('idle'))
    await ready()
    // The field takes the words meanwhile.
    type('close this window')
    enter()
    expect(api.askDesktopAgent).not.toHaveBeenCalled()
    expect(field()).toHaveValue('close this window')
    fx.placed = true
    act(() => { view.store.dispatch(syncSlotRunningFromServer({ slot: SLOT, running: false, stopping: false })) })
    act(() => summon())
    enter()
    await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledTimes(1))
  })

  it('back in a field that kept its words: the app they went to', async () => {
    await summonedPanel()
    type('close this')
    leaves()
    await viewIs('pill')
    const from = calls.length
    comesBack()
    expect(await asks(types, from)).toEqual(['summon', 'ask', 'sendTurn'])
  })

  it('a summon after they left is the newest: no other is made', async () => {
    await summonedPanel()
    leaves()
    comesBack()
    act(() => shortcut())
    expect(await asks(types)).toEqual(['ask', 'sendTurn'])
  })

  it('a follow-up to a run reads it again: the agent may have brought another app forward', async () => {
    const view = await summonedPanel()
    act(() => { view.store.dispatch(startServerTurn({ slot: SLOT, epoch: 0 })) })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument())
    act(() => { view.store.dispatch(syncSlotRunningFromServer({ slot: SLOT, running: false, stopping: false })) })
    await viewIs('pill')
    expect(await asks(types)).toEqual(['summon', 'ask', 'sendTurn'])
  })

  it('words said to a panel that never took the keys: the app in front as they are asked', async () => {
    windowKeys.here = false
    await summonedPanel('voice')
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: true })))
    expect(await asks(() => { fx.host?.setInput('Kiro, close this window'); fx.host?.onAutoSubmit() })).toEqual(['summon', 'ask', 'sendTurn'])
  })

  it('words said while the keys are in another app: the app in front as they are asked', async () => {
    await summonedPanel('voice')
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: true })))
    act(() => { windowKeys.here = false; window.dispatchEvent(new Event('blur')) })
    expect(await asks(() => { fx.host?.setInput('Kiro, close this window'); fx.host?.onAutoSubmit() })).toEqual(['summon', 'ask', 'sendTurn'])
  })
})
