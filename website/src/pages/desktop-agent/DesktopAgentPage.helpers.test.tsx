/**
 * The panel while sub-agents of the run work on after the chat's own turn: the run
 * stays live with its Stop, the field's words join it, and it is done once they are.
 */
import {
  bridge, calls, enter, field, fx, mount, openField, openIsland, panelHidden, panelShown, press, reply, resetDesktopAgentPageCase, sendDispatched, shellStop, SLOT, state, summon, tool, type, viewIs,
} from '../../test/desktopAgentPageSetup'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../api/client'
import type { DesktopAgentRun } from '../../api/client/browserAndComputerUse'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { appendSlotMessage, sseSubagentDone, sseSubagentSpawn, startServerTurn } from '../../store/chatSlice'
import { i18nT } from '../../i18n/t'
import { UNSENT_NEW_CHAT_STORAGE_KEY } from './useDesktopAgentPanel'

const RUNNING = { state: 'running', reason: '', target_app: 'Notes' } as const

beforeEach(() => {
  resetDesktopAgentPageCase()
  fx.sendTurn.mockReset().mockImplementation(sendDispatched)
})

/** The parent's turn ended with its reply in; *run* is what the State then says. */
async function parentDone(run: DesktopAgentRun) {
  const view = mount(state('running'))
  await viewIs('mark')
  const to = (next: DesktopAgentRun) => act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('running'), run: next }) })
  act(() => {
    view.store.dispatch(sseSubagentSpawn({ slot: SLOT, id: 'a1', task: 'tidy the notes', agent: 'kirocrew' }))
    view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
    view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('Two helpers are on it.') }))
  })
  to(run)
  return { ...view, to }
}

describe('a run that a routine started', () => {
  it('says so in the opened run, beside its Stop', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'notice', content: 'Routine: Weekday summary', cls: 'msg msg-info', meta: { routine: 'Weekday summary' } } }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
    })
    await openIsland()
    expect(screen.getByTestId('desktop-agent-routine')).toHaveTextContent(i18nT('desktopAgent.panel.routine', { name: 'Weekday summary' }))
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
  })

  it('shows it also where the person pressed New and left without asking', async () => {
    localStorage.setItem(UNSENT_NEW_CHAT_STORAGE_KEY, '1')
    const view = mount(state('idle'))
    await act(async () => {})
    act(() => {
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running'))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'notice', content: 'Routine: Weekday summary', cls: 'msg msg-info', meta: { routine: 'Weekday summary' } } }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
    })
    await openIsland()
    expect(screen.getByTestId('desktop-agent-routine')).toHaveTextContent('Weekday summary')
  })
})

describe('a routine whose helpers work on', () => {
  it('is found by the first press like any run: its name, the field with its chips, and what the person asks there is theirs', async () => {
    const both = { id: 'c1', selection: true, document: 'budget.xlsx', read: 1 }
    vi.spyOn(api, 'summonDesktopAgent').mockResolvedValue({ front_app: { name: 'Notes', bundle_id: 'com.apple.Notes', context: both } })
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'notice', content: 'Routine: Weekday summary', cls: 'msg msg-info', meta: { routine: 'Weekday summary' } } }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('A helper is on it.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('running'), run: { ...RUNNING, helpers: true } })
    })
    await waitFor(() => expect(vi.mocked(bridge.reportState).mock.lastCall?.[0]).toMatchObject({ live: true, askFirst: true }))
    act(() => openField())
    await viewIs('island')
    expect(screen.getByTestId('desktop-agent-routine')).toHaveTextContent('Weekday summary')
    expect(field()).toHaveFocus()
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.getByTestId('desktop-agent-context')).toHaveTextContent('budget.xlsx'))
    await act(async () => { await new Promise<void>(done => { requestAnimationFrame(() => done()) }) })
    type('summarize this too')
    enter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    // A request of the routine's chat with what the chips showed, and no steer.
    expect(api.askDesktopAgent).toHaveBeenCalledWith(false, 'desktop-send-1', undefined, both)
    expect(fx.sendTurn.mock.calls[0][0]).not.toHaveProperty('steer')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'user', content: 'summarize this too', cls: 'msg msg-user' } })) })
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-routine')).toBeNull())
  })
})

describe('a run that reads as done until the State says that helpers work on', () => {
  it('shows its name, steps and reply again: they are its own, not an earlier run\'s', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'notice', content: 'Routine: Weekday summary', cls: 'msg msg-info', meta: { routine: 'Weekday summary' } } }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('A helper is on it.') }))
    })
    // The chat's turn is over with its reply in, and no word of a helper came yet.
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-stop')).toBeNull())
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('running'), run: { ...RUNNING, helpers: true } }) })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument())
    await openIsland()
    expect(screen.getByTestId('desktop-agent-routine')).toHaveTextContent('Weekday summary')
    expect(screen.getByText('A helper is on it.')).toBeInTheDocument()
  })
})

describe('a run whose helpers work on', () => {
  it('stays live with its Stop, from their own frames before the State says so, and is done after both', async () => {
    const view = await parentDone(RUNNING)
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
    view.to({ ...RUNNING, helpers: true })
    act(() => { view.store.dispatch(sseSubagentDone({ slot: SLOT, id: 'a1' } as never)) })
    // Its report is still to come, and the gateway says when all of it is over.
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: true })))
    view.to({ state: 'idle', reason: 'done', target_app: 'Notes' })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-mark-face')).toHaveAttribute('data-ending', 'done'))
    expect(screen.queryByTestId('desktop-agent-stop')).toBeNull()
  })

  it('the field\'s words are a request that joins it, not a steer', async () => {
    await parentDone({ ...RUNNING, helpers: true })
    await openIsland()
    calls.length = 0
    expect(field()).toBeInTheDocument()
    type('also find the last message')
    enter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(api.askDesktopAgent).toHaveBeenCalledWith(false, 'desktop-send-1', undefined)
    expect(fx.sendTurn.mock.calls[0][0]).not.toHaveProperty('steer')
  })

  it('the shortcut opens the run with the field first: the app is told so while it is folded, and only then', async () => {
    const view = await parentDone({ ...RUNNING, helpers: true })
    const last = () => vi.mocked(bridge.reportState).mock.lastCall?.[0]
    await waitFor(() => expect(last()).toMatchObject({ live: true, askFirst: true }))
    // The Ask app's link, which any program can open, opens no run.
    act(() => summon())
    await viewIs('mark')
    vi.mocked(api.noteDesktopAgentPanelInput).mockClear()
    calls.length = 0
    act(() => openField())
    await viewIs('island')
    // It reads the app the person is in, as every summon does.
    expect(calls).toContain('summon')
    // The press is input on the panel: the run is not paused for it.
    expect(api.noteDesktopAgentPanelInput).toHaveBeenCalledTimes(1)
    expect(field()).toHaveFocus()
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    await waitFor(() => expect(last()).not.toHaveProperty('askFirst'))
    // A helper reported: the chat's own turn acts again, where one press stops.
    press({ key: 'Escape', code: 'Escape' })
    await viewIs('mark')
    await waitFor(() => expect(last()).toHaveProperty('askFirst'))
    act(() => { view.store.dispatch(startServerTurn({ slot: SLOT, epoch: view.store.getState().chat.runEpoch?.[SLOT] ?? 0 })) })
    await waitFor(() => expect(last()).not.toHaveProperty('askFirst'))
    act(() => openField())
    await viewIs('mark')
  })

  it('the app is told that a press opens the field until the field is really on screen', async () => {
    await parentDone({ ...RUNNING, helpers: true })
    const last = () => vi.mocked(bridge.reportState).mock.lastCall?.[0]
    await waitFor(() => expect(last()).toHaveProperty('askFirst'))
    // The opened run waits for the window's room, under the row it leaves.
    fx.held = true
    await openIsland()
    await act(async () => {})
    expect(last()).toHaveProperty('askFirst')
    fx.held = false
    type('x')
    await waitFor(() => expect(last()).not.toHaveProperty('askFirst'))
    // The window hides with the run opened: nobody sees the field.
    act(() => panelHidden())
    await waitFor(() => expect(last()).toHaveProperty('askFirst'))
    act(() => panelShown())
    await waitFor(() => expect(last()).not.toHaveProperty('askFirst'))
  })

  it('while the panel listens a press stops at once, as before: it would open nothing', async () => {
    await parentDone({ ...RUNNING, helpers: true })
    const last = () => vi.mocked(bridge.reportState).mock.lastCall?.[0]
    await waitFor(() => expect(last()).toHaveProperty('askFirst'))
    act(() => { fx.setRecording?.(true) })
    await waitFor(() => expect(last()).toMatchObject({ live: true, listening: true }))
    expect(last()).not.toHaveProperty('askFirst')
    act(() => { fx.setRecording?.(false) })
    await waitFor(() => expect(last()).toHaveProperty('askFirst'))
  })

  it('one Stop is one request', async () => {
    await parentDone({ ...RUNNING, helpers: true })
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(vi.mocked(api.stopDesktopAgent)).toHaveBeenCalledTimes(1))
  })

  it('ended because nobody could tell what still worked: Not done, and it says what to do', async () => {
    const view = await parentDone({ ...RUNNING, helpers: true })
    view.to({ state: 'idle', reason: 'activity_unreadable', target_app: 'Notes' })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-mark-face')).toHaveAttribute('data-ending', 'not-done'))
    const line = screen.getByText(i18nT('desktopAgent.panel.activity_read_failed'))
    expect(screen.queryByText('Two helpers are on it.')).toBeNull()
    // The line says to open it: a press on it opens the run, where the field is.
    expect(screen.queryByTestId('desktop-agent-field')).toBeNull()
    fireEvent.pointerDown(line, { button: 0, isPrimary: true })
    fireEvent.pointerUp(line, { button: 0, isPrimary: true })
    fireEvent.click(line)
    expect(await screen.findByTestId('desktop-agent-field')).toBeInTheDocument()
    // Open, it no longer asks to be opened, and "They are at it" is on neither face.
    expect(screen.getByText(i18nT('desktopAgent.panel.activity_read_failed_open'))).toBeInTheDocument()
    expect(screen.queryByText(i18nT('desktopAgent.panel.activity_read_failed'))).toBeNull()
    expect(screen.queryByText('Two helpers are on it.')).toBeNull()
  })

  it('a request that was not sent stops nothing: the helpers work on', async () => {
    fx.sendTurn.mockResolvedValueOnce({ status: 'transport-error', reason: 'offline' })
    await parentDone({ ...RUNNING, helpers: true })
    vi.spyOn(api, 'getDesktopAgentState').mockResolvedValue({ ...state('running'), run: { ...RUNNING, helpers: true } })
    await openIsland()
    type('also find the last message')
    enter()
    expect(await screen.findByText('offline')).toBeInTheDocument()
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    expect(field()).toHaveValue('also find the last message')
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
  })

  it('stopped, it reads Stopping and keeps its Stop until the last helper has ended', async () => {
    const view = await parentDone({ state: 'stopped', reason: 'person', target_app: 'Notes', helpers: true })
    await openIsland()
    await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(i18nT('desktopAgent.panel.status_stopping')))
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
    view.to({ state: 'stopped', reason: 'person', target_app: 'Notes' })
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-stop')).toBeNull())
  })
})

describe('Stop is on screen, and the tray has it, exactly while something is still to stop', () => {
  const HELPED = { helpers: true } as const
  const STOPPED = { state: 'stopped', reason: 'person', target_app: 'Notes' } as const
  const PAUSED = { state: 'paused', reason: 'person', target_app: 'Notes' } as const
  const DONE = { state: 'idle', reason: 'done', target_app: 'Notes' } as const
  type Case = {
    /** The State's run before the request. */
    run: DesktopAgentRun
    /** What became of a request the person sent; none by default. */
    sent?: 'sending' | 'late' | 'refused'
    /** Then the person pressed Stop, here or in the menu bar, and the gateway took it or
     *  never got it. */
    pressed?: 'taken' | 'tray, taken' | 'failed' | 'tray, failed'
    stop: boolean
    resume?: boolean
  }
  const cases: [string, Case][] = [
    ['idle, never asked', { run: { ...DONE, reason: '' }, stop: false }],
    ['done', { run: DONE, stop: false }],
    ['running', { run: RUNNING, stop: true }],
    ['running, its helpers only', { run: { ...RUNNING, ...HELPED }, stop: true }],
    ['paused', { run: PAUSED, stop: true, resume: true }],
    ['paused with helpers', { run: { ...PAUSED, ...HELPED }, stop: true, resume: true }],
    ['stopping: helpers are still being ended', { run: { ...STOPPED, ...HELPED }, stop: true }],
    ['stopped', { run: STOPPED, stop: false }],
    ...([['done', DONE], ['stopped', STOPPED], ['paused with helpers', { ...PAUSED, ...HELPED }], ['running, its helpers only', { ...RUNNING, ...HELPED }]] as const).flatMap(([name, run]): [string, Case][] => {
      const goes = run.state === 'paused' || run.state === 'running'
      const resume = run.state === 'paused'
      return [
        [`${name}, a request on its way`, { run, sent: 'sending', stop: true, resume }],
        [`${name}, a request nobody can tell of`, { run, sent: 'late', stop: true, resume }],
        [`${name}, a request that was refused`, { run, sent: 'refused', stop: goes, resume }],
        [`${name}, a request nobody can tell of that a Stop ended`, { run, sent: 'late', pressed: 'taken', stop: false }],
        [`${name}, a request nobody can tell of that the menu bar's Stop ended`, { run, sent: 'late', pressed: 'tray, taken', stop: false }],
        [`${name}, a request nobody can tell of and a Stop that failed`, { run, sent: 'late', pressed: 'failed', stop: true, resume }],
        [`${name}, a request nobody can tell of and a Stop of the menu bar that failed`, { run, sent: 'late', pressed: 'tray, failed', stop: true }],
      ]
    }),
  ]

  it.each(cases)('%s', async (_name, { run, sent, pressed, stop, resume = false }) => {
    const now = { ...state('running'), run }
    const view = mount(now)
    vi.spyOn(api, 'getDesktopAgentState').mockResolvedValue(now)
    vi.spyOn(api, 'chatSlots').mockResolvedValue([{ key: SLOT, running: false }] as never)
    const over = { ...now, run: { ...STOPPED, stops: 1 } }
    vi.spyOn(api, 'stopDesktopAgent').mockImplementation(async () => { if (pressed === 'failed') throw new Error('down'); return over })
    await screen.findByTestId('desktop-agent-panel')
    if (sent) {
      if (run.state === 'paused' || run.state === 'running') await openIsland()
      fx.sendTurn.mockImplementation(() => {
        if (sent === 'sending') return new Promise(() => {})
        return Promise.resolve({ status: { late: 'response-late', refused: 'refused' }[sent], body: {} })
      })
      type('and this')
      enter()
      await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
      if (sent === 'late') {
        await screen.findByTestId('desktop-agent-unconfirmed')
        await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: true })))
      }
    }
    // No Stop is on its way: an old one is not this request's.
    if (sent && stop && !run.helpers) expect(screen.queryByText(i18nT('desktopAgent.panel.status_stopping'))).toBeNull()
    if (pressed?.startsWith('tray')) {
      // The app tells the panel at the press, before its own request to the gateway.
      act(() => shellStop())
      if (pressed === 'tray, taken') act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, over) })
    } else if (pressed) {
      fireEvent.click(await screen.findByTestId('desktop-agent-stop'))
      await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    }
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: stop })))
    expect(screen.queryAllByTestId('desktop-agent-stop')).toHaveLength(stop ? 1 : 0)
    if (!stop) return
    if (!screen.queryByTestId('desktop-agent-frame')?.contains(document.activeElement)) await openIsland().catch(() => {})
    expect(screen.queryByTestId('desktop-agent-resume') !== null).toBe(resume)
  })
})
