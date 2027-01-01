/**
 * A request made while another works or right after a Stop: it waits its turn at the
 * gateway, the panel stays with the run that goes on, and says how many wait and how many
 * the last Stop ended.
 */
import { bridge, calls, endDesktopAgentPageCase, enter, field, fx, mount, pressOn, ready, reply, resetDesktopAgentPageCase, runningStore, sendDispatched, shellStop, SLOT, state, tool, type, userRow, viewIs } from '../../test/desktopAgentPageSetup'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api } from '../../api/client'
import type { DesktopAgentRun, DesktopAgentState } from '../../api/client/browserAndComputerUse'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { appendSlotMessage, selectSlotMessages, syncSlotRunningFromServer } from '../../store/chatSlice'
import { sseSlots } from '../../store/dashboardSlice'
import { i18nT } from '../../i18n/t'

const WAITS = { ok: true as const, slot: 'desktop-2', session_key: 'session-2', stops: 1, waits: true as const }
const run = (to: DesktopAgentRun['state'], stops: number, extra: Partial<DesktopAgentRun> = {}): DesktopAgentRun => ({ state: to, reason: to === 'stopped' ? 'person' : '', target_app: 'Notes', stops, ...extra })
const line = () => screen.queryByTestId('desktop-agent-waiting')?.textContent ?? ''
const waiting = (n: number) => i18nT('desktopAgent.panel.waiting', { n })
const cleared = (n: number) => i18nT('desktopAgent.panel.cleared', { n })

beforeEach(() => {
  resetDesktopAgentPageCase()
  fx.sendTurn.mockReset().mockImplementation(sendDispatched)
})
afterEach(endDesktopAgentPageCase)

/** The panel with a run that goes on, its turn running. */
async function running(extra: Partial<DesktopAgentState> = {}) {
  const view = mount({ ...state('running'), run: run('running', 0), ...extra }, runningStore())
  await viewIs('island')
  act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') })) })
  const to = (next: Partial<DesktopAgentState>) => act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('running'), ...next }) })
  /** The turn ends with *said*, and the State says *next*. */
  const ends = (said: string, next: Partial<DesktopAgentState>) => {
    act(() => {
      if (said) view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply(said) }))
      view.store.dispatch(syncSlotRunningFromServer({ slot: SLOT, running: false, stopping: false }))
    })
    to({ ...state('idle'), ...next })
  }
  return { ...view, to, ends }
}

it('says how many wait, and nothing once none does', async () => {
  const view = await running({ waiting: 1 })
  expect(line()).toBe(waiting(1))
  view.to({ run: run('running', 0) })
  await waitFor(() => expect(line()).toBe(''))
})

it('a request behind a Stop is asked after that Stop, waits, and leaves the panel with the run that goes on', async () => {
  let stopped: (next: DesktopAgentState) => void = () => {}
  vi.spyOn(api, 'stopDesktopAgent').mockImplementation(() => new Promise(resolve => { calls.push('stop'); stopped = resolve }))
  vi.spyOn(api, 'askDesktopAgent').mockImplementation(async () => { calls.push('ask'); return WAITS })
  fx.sendTurn.mockImplementation(async () => { calls.push('sendTurn'); return { status: 'queued', body: {} } })
  const view = await running()
  calls.length = 0
  fireEvent.click(screen.getByTestId('desktop-agent-stop'))
  type('open Mail instead')
  enter()
  await waitFor(() => expect(calls).toContain('summon'))
  // The turn it stops still runs: the words are no steer of it, and the ask waits for the Stop.
  expect(calls).toEqual(['stop', 'summon'])
  await act(async () => { stopped({ ...state('stopped'), run: run('stopped', 1, { helpers: true }) }) })
  await waitFor(() => expect(calls).toEqual(['stop', 'summon', 'ask', 'sendTurn']))
  expect(fx.sendTurn.mock.calls[0][0]).toMatchObject({ slot: 'desktop-2', message: 'open Mail instead' })
  expect(fx.sendTurn.mock.calls[0][0]).not.toHaveProperty('steer')
  // It is a card in its own chat, not a row of a turn that began, and the panel is where it was.
  expect(selectSlotMessages(view.store.getState(), 'desktop-2')).toEqual([])
  expect(view.queryClient.getQueryData<DesktopAgentState>(DESKTOP_AGENT_STATE_QUERY_KEY)?.slot).toBe(SLOT)
  expect(field().value).toBe('')
  expect(screen.queryByTestId('desktop-agent-error')).toBeNull()
})

it('the run of the request behind a Stop is no run that is being stopped', async () => {
  const view = await running()
  fireEvent.click(screen.getByTestId('desktop-agent-stop'))
  view.to({ run: run('stopped', 1, { helpers: true }), waiting: 1 })
  await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Stopping$/))
  view.to({ run: run('running', 1) })
  await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Working/))
  expect(screen.getByTestId('desktop-agent-stop')).toHaveAttribute('data-stop-busy', 'false')
})

it('says how many the last Stop ended, by the gateway\'s word, whoever pressed it', async () => {
  const view = await running({ waiting: 1 })
  act(() => shellStop())
  // Until the gateway has answered, the panel claims nothing of what it last heard.
  expect(line()).toBe(waiting(1))
  view.to({ run: run('stopped', 1), cleared: 2 })
  await waitFor(() => expect(line()).toBe(cleared(2)))
  type('next')
  enter()
  await waitFor(() => expect(line()).toBe(''))
})

it('a request that waits has a Stop with no run going on, and the app knows it', async () => {
  const view = await running()
  view.ends('', { waiting: 1 })
  await waitFor(() => expect(line()).toBe(waiting(1)))
  expect(vi.mocked(bridge.reportState).mock.lastCall?.[0]).toMatchObject({ live: true })
  expect(screen.queryByTestId('desktop-agent-pause')).toBeNull()
  vi.spyOn(api, 'stopDesktopAgent').mockResolvedValue({ ...state('idle'), cleared: 1 })
  fireEvent.click(screen.getByTestId('desktop-agent-stop'))
  await waitFor(() => expect(line()).toBe(cleared(1)))
  await waitFor(() => expect(vi.mocked(bridge.reportState).mock.lastCall?.[0]).toMatchObject({ live: false }))
})

it('the run before a request that waits reads as it ended, and its reply stays', async () => {
  const view = await running({ waiting: 1 })
  view.ends('The note is saved.', { waiting: 1 })
  await waitFor(() => expect(screen.getByTestId('desktop-agent-reply')).toHaveTextContent('The note is saved.'))
  expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(i18nT('desktopAgent.panel.status_done'))
  // With no run going on, the one Stop says that it stops what waits.
  expect(screen.getByTestId('desktop-agent-stop')).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_queued'))
  expect(screen.getByTestId('desktop-agent-stop-word')).toHaveTextContent('Stop queued')
  // The next one takes the panel, with its own Stop.
  act(() => {
    view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'user', content: 'and print it', cls: 'msg msg-u' } }))
    view.store.dispatch(syncSlotRunningFromServer({ slot: SLOT, running: true, stopping: false }))
  })
  view.to({ run: run('running', 0) })
  await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Working/))
  expect(line()).toBe('')
  expect(screen.getByTestId('desktop-agent-stop')).toHaveAccessibleName(i18nT('desktopAgent.panel.stop'))
})

it('nobody attends: the line beside the icon says what waits, and what the person opened stays open as it starts', async () => {
  fx.attends = false
  const view = mount({ ...state('idle'), waiting: 1 })
  await viewIs('mark')
  expect(screen.getByTestId('desktop-agent-run-label')).toHaveTextContent(waiting(1))
  pressOn(screen.getByTestId('desktop-agent-run-label'))
  await viewIs('pill')
  expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
  act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
  await viewIs('island')
})

it('a first Stop that fails takes nothing from the second, which is still out', async () => {
  const out: { ok: (next: DesktopAgentState) => void; fails: (why: Error) => void }[] = []
  vi.spyOn(api, 'stopDesktopAgent').mockImplementation(() => new Promise((ok, fails) => { out.push({ ok, fails }) }))
  const ask = vi.spyOn(api, 'askDesktopAgent').mockResolvedValue(WAITS)
  fx.sendTurn.mockResolvedValue({ status: 'queued', body: {} })
  await running()
  calls.length = 0
  fireEvent.click(screen.getByTestId('desktop-agent-stop'))
  fireEvent.click(screen.getByTestId('desktop-agent-stop'))
  await act(async () => { out[0].fails(new Error('unreachable')) })
  expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Stopping$/)
  expect(screen.queryByTestId('desktop-agent-error')).toBeNull()
  type('open Mail instead')
  enter()
  await waitFor(() => expect(calls).toContain('summon'))
  expect(ask).not.toHaveBeenCalled()
  await act(async () => { out[1].ok({ ...state('stopped'), run: run('stopped', 1, { helpers: true }) }) })
  await waitFor(() => expect(fx.sendTurn).toHaveBeenCalled())
  expect(ask).toHaveBeenCalledTimes(1)
  expect(fx.sendTurn.mock.calls[0][0]).not.toHaveProperty('steer')
})

it('a request behind two Stops waits for both, and the newer one says the state', async () => {
  const out: ((next: DesktopAgentState) => void)[] = []
  vi.spyOn(api, 'stopDesktopAgent').mockImplementation(() => new Promise(ok => { out.push(ok) }))
  const ask = vi.spyOn(api, 'askDesktopAgent').mockResolvedValue(WAITS)
  fx.sendTurn.mockResolvedValue({ status: 'queued', body: {} })
  const view = await running()
  calls.length = 0
  fireEvent.click(screen.getByTestId('desktop-agent-stop'))
  fireEvent.click(screen.getByTestId('desktop-agent-stop'))
  type('open Mail instead')
  enter()
  await waitFor(() => expect(calls).toContain('summon'))
  // The first one can still arrive, and would end what is asked before it.
  await act(async () => { out[1]({ ...state('stopped'), run: run('stopped', 2, { helpers: true }) }) })
  expect(ask).not.toHaveBeenCalled()
  view.to({ run: run('stopped', 2) })
  await act(async () => { out[0]({ ...state('stopped'), run: run('stopped', 1, { helpers: true }) }) })
  await waitFor(() => expect(fx.sendTurn).toHaveBeenCalled())
  expect(ask).toHaveBeenCalledTimes(1)
  expect(view.queryClient.getQueryData<DesktopAgentState>(DESKTOP_AGENT_STATE_QUERY_KEY)?.run).toEqual(run('stopped', 2))
})

it('a second Stop that fails has the State read again, since the first one\'s answer was not shown', async () => {
  const out: { ok: (next: DesktopAgentState) => void; fails: (why: Error) => void }[] = []
  vi.spyOn(api, 'stopDesktopAgent').mockImplementation(() => new Promise((ok, fails) => { out.push({ ok, fails }) }))
  const view = await running()
  fireEvent.click(screen.getByTestId('desktop-agent-stop'))
  fireEvent.click(screen.getByTestId('desktop-agent-stop'))
  await act(async () => { out[0].ok({ ...state('stopped'), run: run('stopped', 1) }) })
  act(() => { view.store.dispatch(syncSlotRunningFromServer({ slot: SLOT, running: false, stopping: false })) })
  // No frame with the stopped run reached this page.
  const read = vi.spyOn(api, 'getDesktopAgentState').mockResolvedValue({ ...state('stopped'), run: run('stopped', 1) })
  expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Stopping$/)
  await act(async () => { out[1].fails(new Error('unreachable')) })
  await waitFor(() => expect(read).toHaveBeenCalled())
  await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).not.toHaveTextContent(/^Stopping$/))
  expect(screen.queryByTestId('desktop-agent-error')).toBeNull()
})

it('behind a Stop that failed nothing is asked, and the next send goes out', async () => {
  let fails: (why: Error) => void = () => {}
  vi.spyOn(api, 'stopDesktopAgent').mockImplementation(() => new Promise((_ok, no) => { fails = no }))
  const ask = vi.spyOn(api, 'askDesktopAgent').mockResolvedValue(WAITS)
  await running()
  calls.length = 0
  fireEvent.click(screen.getByTestId('desktop-agent-stop'))
  type('open Mail instead')
  enter()
  await waitFor(() => expect(calls).toContain('summon'))
  await act(async () => { fails(new Error('unreachable')) })
  await waitFor(() => expect(field().value).toBe('open Mail instead'))
  expect(screen.getByTestId('desktop-agent-error')).toHaveTextContent(i18nT('desktopAgent.panel.action_failed'))
  expect(ask).not.toHaveBeenCalled()
  // The run goes on, so the same words guide it now.
  enter()
  await waitFor(() => expect(fx.sendTurn.mock.lastCall?.[0]).toMatchObject({ steer: true, message: 'open Mail instead' }))
})

it.each([
  ['the run', { helpers: true }],
  ['a turn of its chat that no run of the agent started', {}],
])('a panel that loads while a Stop ends %s asks for what is typed, and guides nothing', async (_what, extra) => {
  const ask = vi.spyOn(api, 'askDesktopAgent').mockResolvedValue(WAITS)
  fx.sendTurn.mockResolvedValue({ status: 'queued', body: {} })
  const view = await running({ run: run('stopped', 1, extra) })
  act(() => { view.store.dispatch(sseSlots([{ key: SLOT, messages: 1, running: true, stopping: !('helpers' in extra) }])) })
  type('open Mail instead')
  enter()
  await waitFor(() => expect(fx.sendTurn).toHaveBeenCalled())
  expect(ask).toHaveBeenCalledTimes(1)
  expect(fx.sendTurn.mock.calls[0][0]).not.toHaveProperty('steer')
})

it.each([
  ['its card', { role: 'queued', content: 'open Mail instead', cls: 'msg msg-u' }, false],
  ['nothing of it, though the turn before it runs', null, true],
])('words whose answer came too late count as sent by %s', async (_what, row, comesBack) => {
  vi.spyOn(api, 'askDesktopAgent').mockResolvedValue({ ...WAITS, slot: SLOT })
  vi.spyOn(api, 'chatSlots').mockResolvedValue([{ key: SLOT, running: true }] as never)
  const view = await running({ run: run('stopped', 1, { helpers: true }) })
  fx.sendTurn.mockImplementation(async (turn: { meta: { sendId: string } }) => {
    if (row) view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { ...row, meta: { sendId: turn.meta.sendId } } }))
    return { status: 'response-late', body: {} }
  })
  type('open Mail instead')
  enter()
  await waitFor(() => expect(fx.sendTurn).toHaveBeenCalled())
  await act(async () => {})
  expect(field().value).toBe(comesBack ? 'open Mail instead' : '')
  expect(screen.queryByTestId('desktop-agent-unconfirmed') !== null).toBe(comesBack)
})

it.each([
  ['the field as it was', 'open Mail instead', ''],
  ['other words of the person', 'open Mail instead, and print it', 'open Mail instead, and print it'],
])('the card of such words can still come, and leaves %s', async (_what, inField, left) => {
  vi.spyOn(api, 'askDesktopAgent').mockResolvedValue({ ...WAITS, slot: SLOT })
  const view = await running({ run: run('stopped', 1, { helpers: true }) })
  fx.sendTurn.mockResolvedValue({ status: 'response-late', body: {} })
  type('open Mail instead')
  enter()
  await screen.findByTestId('desktop-agent-unconfirmed')
  await waitFor(() => expect(field().value).toBe('open Mail instead'))
  await act(async () => {})
  if (inField !== field().value) type(inField)
  const { sendId } = (fx.sendTurn.mock.calls[0][0] as { meta: { sendId: string } }).meta
  act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'queued', content: 'open Mail instead', cls: 'msg msg-u', meta: { sendId } } })) })
  await waitFor(() => expect(screen.queryByTestId('desktop-agent-unconfirmed')).toBeNull())
  expect(field().value).toBe(left)
})

it('a gateway that keeps no request for later refuses it as before', async () => {
  vi.spyOn(api, 'askDesktopAgent').mockResolvedValue({ ok: false, error: 'desktop_agent_busy' })
  const view = mount(state('idle'))
  await ready()
  type('again')
  enter()
  expect(await screen.findByText(i18nT('desktopAgent.panel.busy'))).toBeInTheDocument()
  expect(field().value).toBe('again')
  expect(userRow(view.store)).toBeUndefined()
})
