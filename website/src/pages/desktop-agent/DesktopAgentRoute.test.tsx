/**
 * `/desktop-agent` and the Ask Kiro Crew feature preview. The desktop app never shows
 * the panel while the preview is off, but the page can be opened by hand: it then
 * mounts nothing of the panel, unless a run is going, which keeps its Stop.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { api } from '../../api/client'
import { AWAY_ATTR } from '../../components/pressArm'
import type { DesktopAgentState } from '../../api/client/browserAndComputerUse'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { useDesktopAgentState } from '../../hooks/useDesktopAgent'
import { bridge, calls, endDesktopAgentPageCase, fx, openIsland, panelHidden, panelShown, reply, resetDesktopAgentPageCase, sendDispatched, shortcut, SLOT, state, type } from '../../test/desktopAgentPageSetup'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import { appendSlotMessage, settleStopNotRunning, startServerTurn } from '../../store/chatSlice'
import { cachePreviewFlag, PREVIEW_ASK_KIRO_CREW } from '../../utils/previewFlags'
import { endVoiceSession, setDuplexPicked } from '../../lib/duplexVoice'
import DesktopAgentRoute from './DesktopAgentRoute'
import { INPUT_MODE_STORAGE_KEY, UNSENT_WORDS_STORAGE_KEY } from './useDesktopAgentPanel'

/** The gateway's own answer, as each State carries it; the dashboard's copy of the
 *  switch stays off through these cases unless one says otherwise. */
const OFF = { preview: false }
/** Command+D on the page; true when something took the key. */
const commandD = () => !fireEvent.keyDown(document.body, { key: 'd', code: 'KeyD', metaKey: true })

function open(initial: DesktopAgentState) {
  vi.spyOn(api, 'getDesktopAgentState').mockResolvedValue(initial)
  const store = createTestStore()
  const view = renderWithProviders(<DesktopAgentRoute />, { route: '/desktop-agent', store })
  /** The gateway sends another State. */
  const now = (next: DesktopAgentState) => act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, next) })
  return { ...view, now, store }
}

beforeEach(() => {
  resetDesktopAgentPageCase()
  fx.sendTurn.mockReset()
  fx.sendTurn.mockImplementation(sendDispatched)
})
afterEach(() => {
  vi.useRealTimers()
  endDesktopAgentPageCase()
  localStorage.removeItem(PREVIEW_ASK_KIRO_CREW)
})

describe('desktop agent route: the feature preview', () => {
  it('off with no run: draws nothing, and Command+D and a click change and send nothing', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    const { queryClient, now } = open(state('idle', OFF))
    await waitFor(() => expect(queryClient.getQueryData(DESKTOP_AGENT_STATE_QUERY_KEY)).toBeTruthy())
    expect(screen.queryByTestId('desktop-agent-panel')).toBeNull()
    expect(commandD()).toBe(false)
    fireEvent.pointerDown(document.body)
    expect(localStorage.getItem(INPUT_MODE_STORAGE_KEY)).toBe('typing')
    expect(calls).toEqual([])
    expect(fx.startVoice).not.toHaveBeenCalled()
    expect(api.noteDesktopAgentPanelInput).not.toHaveBeenCalled()
    expect(bridge.reportState).not.toHaveBeenCalled()

    // The same keys reach the panel once the preview is on.
    now(state('idle'))
    await screen.findByTestId('desktop-agent-field')
    expect(commandD()).toBe(true)
    expect(localStorage.getItem(INPUT_MODE_STORAGE_KEY)).toBe('voice')
  })

  it.each([[true, false], [false, true]])('the gateway says %s and this browser\'s copy %s, as with a config file nobody can read: the gateway decides', async (gateway, copy) => {
    cachePreviewFlag(PREVIEW_ASK_KIRO_CREW, copy)
    const { queryClient } = open(state('idle', { preview: gateway }))
    await waitFor(() => expect(queryClient.getQueryData(DESKTOP_AGENT_STATE_QUERY_KEY)).toBeTruthy())
    if (gateway) await screen.findByTestId('desktop-agent-field')
    else expect(screen.queryByTestId('desktop-agent-panel')).toBeNull()
  })

  it.each([true, false])('a State that could not be read: this browser\'s copy, %s, decides, and the panel says so', async copy => {
    cachePreviewFlag(PREVIEW_ASK_KIRO_CREW, copy)
    vi.spyOn(api, 'getDesktopAgentState').mockRejectedValue(new Error('down'))
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    renderWithProviders(<DesktopAgentRoute />, { route: '/desktop-agent', store: createTestStore() })
    expect(Boolean(screen.queryByTestId('desktop-agent-panel'))).toBe(copy)
    for (let n = 0; n < 5; n += 1) await act(async () => { await vi.advanceTimersByTimeAsync(5_000) })
    expect(api.getDesktopAgentState).toHaveBeenCalled()
    if (copy) expect(screen.getByTestId('desktop-agent-state-error')).toBeInTheDocument()
    else expect(screen.queryByTestId('desktop-agent-panel')).toBeNull()
  })

  it.each(['idle', 'running'] as const)('in a browser, with no app: never the panel, whatever State a frame left (%s)', async run => {
    delete window.desktopAgentAPI
    vi.spyOn(api, 'getDesktopAgentState').mockResolvedValue(state(run))
    const Cached = () => <output>{useDesktopAgentState().state?.run.state}</output>
    const { queryClient } = renderWithProviders(<><DesktopAgentRoute /><Cached /></>, { route: '/desktop-agent', store: createTestStore() })
    act(() => { queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state(run)) })
    // The page has the State by now.
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(run))
    expect(screen.queryByTestId('desktop-agent-panel')).toBeNull()
    expect(commandD()).toBe(false)
    expect(api.getDesktopAgentState).not.toHaveBeenCalled()
  })

  it('off with a run going: the page is there with Stop, tells the app when the run is over, then goes', async () => {
    const { now } = open(state('running', OFF))
    expect(await screen.findByTestId('desktop-agent-stop')).toBeInTheDocument()
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: true, listening: false })))
    now(state('idle', OFF))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-panel')).toBeNull())
    expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false }))
    expect(commandD()).toBe(false)
  })

  it('on again with no frame to say so: the app showing the panel has the page read the State, so it is not empty', async () => {
    const { queryClient } = open(state('idle', OFF))
    await waitFor(() => expect(queryClient.getQueryData(DESKTOP_AGENT_STATE_QUERY_KEY)).toBeTruthy())
    expect(screen.queryByTestId('desktop-agent-panel')).toBeNull()
    vi.spyOn(api, 'getDesktopAgentState').mockResolvedValue(state('idle'))
    act(() => panelShown())
    expect(await screen.findByTestId('desktop-agent-field')).toBeInTheDocument()
  })

  it.each([true, false])('shown while there is nothing to draw: the window is hidden again, so it keeps no keys (app says it shows: %s)', async says => {
    if (!says) delete (bridge as Partial<typeof bridge>).onPanelShown
    open(state('idle', OFF))
    await waitFor(() => expect(bridge.hidePanel).toHaveBeenCalledTimes(1))
    act(() => (says ? panelShown() : void window.dispatchEvent(new Event('focus'))))
    await waitFor(() => expect(bridge.hidePanel).toHaveBeenCalledTimes(2))
    expect(screen.queryByTestId('desktop-agent-panel')).toBeNull()
  })

  it('on again, but the State read as the panel shows fails: the panel is there and says so', async () => {
    open(state('idle', OFF))
    await waitFor(() => expect(bridge.hidePanel).toHaveBeenCalledTimes(1))
    act(() => { cachePreviewFlag(PREVIEW_ASK_KIRO_CREW, true) })
    vi.spyOn(api, 'getDesktopAgentState').mockRejectedValue(new Error('down'))
    act(() => panelShown())
    await screen.findByTestId('desktop-agent-panel', {}, { timeout: 15_000 })
    expect(await screen.findByTestId('desktop-agent-state-error')).toBeInTheDocument()
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
  }, 20_000)

  it('on again while the window is hidden: the panel starts out of view, so no card\'s wait runs unseen', async () => {
    open(state('idle', OFF))
    await waitFor(() => expect(bridge.hidePanel).toHaveBeenCalled())
    vi.spyOn(api, 'getDesktopAgentState').mockResolvedValue(state('idle'))
    act(() => panelHidden())
    expect(await screen.findByTestId('desktop-agent-panel')).toHaveAttribute(AWAY_ATTR)
    act(() => panelShown())
    await waitFor(() => expect(screen.getByTestId('desktop-agent-panel')).not.toHaveAttribute(AWAY_ATTR))
  })

  it('a read that fails once and then answers the same as before: the gateway decides again', async () => {
    open(state('idle'))
    await screen.findByTestId('desktop-agent-field')
    vi.spyOn(api, 'getDesktopAgentState').mockRejectedValue(new Error('down'))
    act(() => panelShown())
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-panel')).toBeNull(), { timeout: 15_000 })
    vi.spyOn(api, 'getDesktopAgentState').mockResolvedValue(state('idle'))
    act(() => panelShown())
    expect(await screen.findByTestId('desktop-agent-field')).toBeInTheDocument()
  }, 20_000)

  it('a first State that cannot be read, with nothing to draw: the window is hidden, also when shown again', async () => {
    vi.spyOn(api, 'getDesktopAgentState').mockRejectedValue(new Error('down'))
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    renderWithProviders(<DesktopAgentRoute />, { route: '/desktop-agent', store: createTestStore() })
    const later = async () => { for (let n = 0; n < 5; n += 1) await act(async () => { await vi.advanceTimersByTimeAsync(5_000) }) }
    expect(bridge.hidePanel).not.toHaveBeenCalled()
    await later()
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
    act(() => panelShown())
    await later()
    expect(bridge.hidePanel).toHaveBeenCalledTimes(2)
  })

  it('an app that does not say it shows the panel: the first press waits for the panel, which hears it', async () => {
    delete (bridge as Partial<typeof bridge>).onPanelShown
    let answer = (_state: DesktopAgentState) => {}
    vi.spyOn(api, 'getDesktopAgentState').mockImplementation(() => new Promise(resolve => { answer = resolve }))
    renderWithProviders(<DesktopAgentRoute />, { route: '/desktop-agent', store: createTestStore() })
    await waitFor(() => expect(api.getDesktopAgentState).toHaveBeenCalled())
    expect(bridge.onShortcut).not.toHaveBeenCalled()
    // Off, then on again after a repair nobody told of: still the page's to hear.
    await act(async () => { answer(state('idle', OFF)) })
    act(() => { window.dispatchEvent(new Event('focus')) })
    expect(bridge.onShortcut).not.toHaveBeenCalled()
    await act(async () => { answer(state('idle')) })
    await screen.findByTestId('desktop-agent-field')
    expect(bridge.onShortcut).toHaveBeenCalled()
  })

  it('hidden as the preview went off with no frame: the page reads the State, so a reply being read out ends', async () => {
    open(state('idle'))
    await screen.findByTestId('desktop-agent-field')
    vi.spyOn(api, 'getDesktopAgentState').mockResolvedValue(state('idle', OFF))
    act(() => panelHidden())
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-panel')).toBeNull())
  })

  it.each([false, true])('words steered into a run that ends before the chat refuses them are kept for the next panel (already open: %s)', async reopened => {
    const { now, store } = open(state('running', OFF))
    await openIsland()
    act(() => { store.dispatch(startServerTurn({ slot: SLOT, epoch: 0 })) })
    let answer = (_receipt: Record<string, unknown>) => {}
    fx.sendTurn.mockImplementation(() => new Promise(resolve => { answer = resolve }))
    type('then press 4')
    fireEvent.click(screen.getByTestId('desktop-agent-send'))
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    act(() => { store.dispatch(settleStopNotRunning({ slot: SLOT })) })
    now(state('idle', OFF))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-panel')).toBeNull())
    expect(localStorage.getItem(UNSENT_WORDS_STORAGE_KEY)).toBeNull()
    if (reopened) {
      now(state('idle'))
      await screen.findByTestId('desktop-agent-field')
    }
    await act(async () => { answer({ status: 'transport-error', body: {} }) })
    if (reopened) await waitFor(() => expect(screen.getByTestId('desktop-agent-field')).toHaveValue('then press 4'))
    else expect(localStorage.getItem(UNSENT_WORDS_STORAGE_KEY)).toBe('then press 4')
    localStorage.removeItem(UNSENT_WORDS_STORAGE_KEY)
  })

  it('turned off while idle: the page goes, and takes no key', async () => {
    const { now } = open(state('idle'))
    await screen.findByTestId('desktop-agent-field')
    now(state('idle', OFF))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-panel')).toBeNull())
    expect(commandD()).toBe(false)
  })

  it('turned off while a session listens: the app hears that nothing does any more, and a reply being read stops', async () => {
    const { now } = open(state('idle'))
    await screen.findByTestId('desktop-agent-panel')
    act(() => shortcut())
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ listening: true })))
    fx.stopSpeaking.mockClear()
    now(state('idle', OFF))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-panel')).toBeNull())
    expect(bridge.reportState).toHaveBeenLastCalledWith({ live: false, listening: false, tray: 'rest' })
    expect(fx.stopSpeaking).toHaveBeenCalled()
  })

  it('turned off with words not sent: they are in the field when it is on again', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    const { now } = open(state('idle'))
    fireEvent.change(await screen.findByTestId('desktop-agent-field'), { target: { value: 'add milk to my list' } })
    now(state('idle', OFF))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-field')).toBeNull())
    now(state('idle'))
    expect(await screen.findByTestId('desktop-agent-field')).toHaveValue('add milk to my list')
  })

  it('turned off during a provider\'s conversation: the words heard are in the field when it is on again', async () => {
    const { now } = open(state('idle', { duplex_voice: 'acme' }))
    await screen.findByTestId('desktop-agent-panel')
    act(() => shortcut())
    await waitFor(() => expect(fx.startVoice).toHaveBeenCalled())
    act(() => fx.host?.setInput('Kiro, open'))
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    now(state('idle', { ...OFF, duplex_voice: 'acme' }))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-panel')).toBeNull())
    now(state('idle'))
    expect(await screen.findByTestId('desktop-agent-field')).toHaveValue('Kiro, open')
    act(() => { setDuplexPicked(''); endVoiceSession() })
  })

  it.each([
    ['one capture', false],
    ['a hands-free session', true],
  ])('turned off while macOS answers for the microphone: %s records nothing after the panel is gone', async (_what, streaming) => {
    fx.streaming = streaming
    let answer: (status: DesktopAgentMicStatus) => void = () => {}
    bridge.getMicStatus.mockImplementation(() => new Promise(resolve => { answer = resolve }))
    const { now } = open(state('idle'))
    await screen.findByTestId('desktop-agent-panel')
    act(() => shortcut())
    now(state('idle', OFF))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-panel')).toBeNull())
    await act(async () => { answer('granted') })
    expect(fx.startVoice).not.toHaveBeenCalled()
  })

  it.each([false, true])('turned off while the microphone opens (a session: %s): the start is no longer wanted', async streaming => {
    fx.streaming = streaming
    const { now } = open(state('idle'))
    await screen.findByTestId('desktop-agent-panel')
    act(() => shortcut())
    await waitFor(() => expect(fx.startVoice).toHaveBeenCalledTimes(1))
    const { wanted } = fx.startVoice.mock.calls[0][0] as { wanted: () => boolean }
    expect(wanted()).toBe(true)
    now(state('idle', OFF))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-panel')).toBeNull())
    expect(wanted()).toBe(false)
  })

  it('turned off with words for a new chat: they go to a new one when it is on again', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    const view = open(state('idle'))
    await screen.findByTestId('desktop-agent-field')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') })) })
    fireEvent.click(await screen.findByTestId('desktop-agent-new'))
    fireEvent.change(screen.getByTestId('desktop-agent-field'), { target: { value: 'add milk to my list' } })
    view.now(state('idle', OFF))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-field')).toBeNull())
    view.now(state('idle'))
    const field = await screen.findByTestId('desktop-agent-field')
    expect(field).toHaveValue('add milk to my list')
    fireEvent.keyDown(field, { key: 'Enter', code: 'Enter' })
    await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledExactlyOnceWith(true, expect.any(String), undefined))
  })

  it('turned off during a run: Stop stays', async () => {
    const { now } = open(state('running'))
    await screen.findByTestId('desktop-agent-stop')
    now(state('running', OFF))
    await waitFor(() => expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument())
  })
})
