/**
 * The Ask app's click on the desktop agent panel (`desktop-agent:summon`, the
 * shell's answer to `kirocrew://ask`). Any program on the Mac can open that
 * link, so it records the summon and puts the keys in the field in either
 * input mode: it never opens the microphone (whose endpointing sends what it
 * heard), never sends and never stops. The shortcut, the person's own key,
 * keeps its meanings, which are `DesktopAgentPage.test.tsx`'s.
 */
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import { bridge, calls, endDesktopAgentPageCase, field, fx, mount, resetDesktopAgentPageCase, shortcut, state, summon } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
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
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: false, listening: true }))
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
