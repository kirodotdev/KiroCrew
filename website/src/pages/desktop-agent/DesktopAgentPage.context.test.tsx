/**
 * What goes with a request besides its words: the chips under the field, what a
 * cross leaves out, what a send names of them, and when they are dropped.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { bridge, calls, endDesktopAgentPageCase, enter, field, fx, iconRuns, mount, ready, reply, resetDesktopAgentPageCase, sendDispatched, shortcut, SLOT, state, type, viewIs, windowKeys } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
import type { DesktopAgentContext } from '../../api/client/browserAndComputerUse'
import { i18nT } from '../../i18n/t'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { appendSlotMessage, startServerTurn, syncSlotRunningFromServer } from '../../store/chatSlice'
import { FORGET_AFTER_MS } from './DesktopAgentPage'
import { INPUT_MODE_STORAGE_KEY, UNSENT_WORDS_STORAGE_KEY } from './useDesktopAgentPanel'

beforeEach(() => { resetDesktopAgentPageCase(); fx.sendTurn.mockReset().mockImplementation(sendDispatched); vi.spyOn(api, 'forgetDesktopAgentContext').mockResolvedValue({}); localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing') })
afterEach(() => { vi.useRealTimers(); endDesktopAgentPageCase() })

const BOTH: DesktopAgentContext = { id: 'c1', selection: true, document: 'budget.xlsx', read: 1 }
const finds = (context?: DesktopAgentContext) =>
  vi.spyOn(api, 'summonDesktopAgent').mockImplementation(async () => { calls.push('summon'); return { front_app: { name: 'Notes', bundle_id: 'com.apple.Notes', ...(context && { context }) } } })
const chips = () => screen.queryByTestId('desktop-agent-context')
const leaveOut = (name: string) => fireEvent.click(screen.getByRole('button', { name: i18nT('desktopAgent.panel.context_leave_out', { name }) }))
const goes = () => { windowKeys.here = false; window.dispatchEvent(new Event('blur')) }
const comesBack = () => { windowKeys.here = true; window.dispatchEvent(new Event('focus')) }

const painted = () => act(async () => { await new Promise<void>(done => { requestAnimationFrame(() => done()) }) })

async function summoned() {
  mount(state('idle'))
  await ready()
  await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
  act(() => shortcut())
  await waitFor(() => expect(calls).toContain('summon'))
  await act(async () => {})
  await painted()
}
async function sends(words = 'rewrite this') {
  type(words)
  enter()
  await waitFor(() => expect(fx.sendTurn).toHaveBeenCalled())
}

describe('desktop agent panel: what goes with a request', () => {
  it('names the selection and the document under the field, and the send names them back', async () => {
    finds(BOTH)
    await summoned()
    expect(within(chips()!).getAllByRole('listitem').map(chip => chip.textContent)).toEqual([i18nT('desktopAgent.panel.context_selection'), 'budget.xlsx'])
    await sends()
    expect(api.askDesktopAgent).toHaveBeenCalledExactlyOnceWith(false, expect.any(String), undefined, BOTH)
    expect(chips()).toBeNull()
  })

  it('says when only the start of the selected text fits', async () => {
    finds({ ...BOTH, cut: true })
    await summoned()
    expect(chips()).toHaveTextContent(i18nT('desktopAgent.panel.context_selection_cut'))
    finds({ id: 'c3', selection: false, too_long: true, document: '', read: 3 })
    act(() => shortcut())
    await waitFor(() => expect(chips()).toHaveTextContent(i18nT('desktopAgent.panel.context_selection_too_long')))
  })

  it('a cross leaves its part out, and no read brings anything new into that draft', async () => {
    finds(BOTH)
    await summoned()
    leaveOut(i18nT('desktopAgent.panel.context_selection'))
    expect(document.activeElement).toBe(field())
    type('rewrite this')
    act(goes)
    finds({ ...BOTH, id: 'c2', read: 2 })
    act(comesBack)
    act(() => shortcut())
    await act(async () => {})
    expect(calls).toEqual(['summon'])
    expect(chips()).toHaveTextContent('budget.xlsx')
    expect(chips()).not.toHaveTextContent(i18nT('desktopAgent.panel.context_selection'))
    await sends()
    const [[, , , sent]] = vi.mocked(api.askDesktopAgent).mock.calls
    expect(sent).toMatchObject({ id: 'c1', selection: false, document: 'budget.xlsx' })
  })

  it('a cleared draft is over: the next one has its chips', async () => {
    finds(BOTH)
    await summoned()
    leaveOut('budget.xlsx')
    type('rewrite this')
    type('')
    await waitFor(() => expect(chips()).toHaveTextContent('budget.xlsx'))
    expect(vi.mocked(api.forgetDesktopAgentContext).mock.calls).toEqual([[1]])
  })

  it('with no chip left the app is still read, and nothing of it goes along', async () => {
    finds({ ...BOTH, selection: false })
    await summoned()
    leaveOut('budget.xlsx')
    expect(vi.mocked(api.forgetDesktopAgentContext).mock.calls).toEqual([[1]])
    type('close this window')
    act(goes)
    finds({ ...BOTH, id: 'c2', read: 2 })
    await sends('close this window')
    expect(calls.filter(call => call === 'summon')).toHaveLength(2)
    expect(chips()).toBeNull()
    expect(api.askDesktopAgent).toHaveBeenCalledExactlyOnceWith(false, expect.any(String), undefined)
  })

  it('New is another draft, which has its chips', async () => {
    fx.attends = false
    finds(BOTH)
    const view = mount(state('running'))
    await iconRuns()
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle'))
    })
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false })))
    act(() => shortcut())
    await viewIs('island')
    act(() => shortcut())
    await viewIs('pill')
    await waitFor(() => expect(chips()).toHaveTextContent('budget.xlsx'))
    leaveOut('budget.xlsx')
    expect(chips()).not.toHaveTextContent('budget.xlsx')
    fireEvent.click(screen.getByTestId('desktop-agent-new'))
    await waitFor(() => expect(chips()).toHaveTextContent('budget.xlsx'))
    expect(api.summonDesktopAgent).toHaveBeenLastCalledWith(true)
  })

  it('a cross while a read is out ends what goes along: the gateway has what nobody saw', async () => {
    finds(BOTH)
    await summoned()
    let answer!: () => void
    vi.spyOn(api, 'summonDesktopAgent').mockImplementation(() => new Promise(done => { answer = () => done({ front_app: { name: 'Notes', bundle_id: 'n', context: { ...BOTH, id: 'c9', read: 5 } } }) }))
    act(goes)
    act(comesBack)
    leaveOut(i18nT('desktopAgent.panel.context_selection'))
    await act(async () => answer())
    expect(chips()).toBeNull()
    expect(vi.mocked(api.forgetDesktopAgentContext).mock.calls).toEqual([[5]])
  })

  it('a read that finds the same again starts the time of the chips anew', async () => {
    finds(BOTH)
    await summoned()
    type('rewrite')
    vi.useFakeTimers()
    act(goes)
    finds({ ...BOTH, read: 2 })
    await act(async () => comesBack())
    act(() => { vi.advanceTimersByTime(539_000) })
    act(goes)
    finds({ ...BOTH, read: 3 })
    await act(async () => comesBack())
    act(() => { vi.advanceTimersByTime(539_000) })
    expect(chips()).not.toBeNull()
    act(() => { vi.advanceTimersByTime(2_000) })
    expect(chips()).toBeNull()
    expect(vi.mocked(api.forgetDesktopAgentContext).mock.calls).toEqual([[3]])
  })

  it('a reload brings the words back and nothing with them', async () => {
    localStorage.setItem(UNSENT_WORDS_STORAGE_KEY, 'rewrite this')
    finds(BOTH)
    await summoned()
    expect(field()).toHaveValue('rewrite this')
    expect(chips()).toBeNull()
    enter()
    await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledExactlyOnceWith(false, expect.any(String), undefined))
  })

  it('shows none when the app says neither, when the summon fails, and at rest', async () => {
    fx.attends = false
    finds()
    await summoned()
    expect(chips()).toBeNull()
    finds(BOTH)
    act(() => shortcut())
    await waitFor(() => expect(chips()).not.toBeNull())
    act(() => { goes(); fireEvent.blur(field(), { relatedTarget: null }) })
    await viewIs('orb')
    expect(chips()).toBeNull()
    vi.spyOn(api, 'summonDesktopAgent').mockRejectedValue(new Error('down'))
    act(() => shortcut())
    await viewIs('pill')
    await waitFor(() => expect(chips()).toBeNull())
  })

  it('reads the app again as the keys come back, so the chips are of the app the person was in', async () => {
    finds(BOTH)
    await summoned()
    type('sum this up')
    act(goes)
    finds({ id: 'c2', selection: false, document: 'ex.com', read: 2 })
    act(comesBack)
    await waitFor(() => expect(chips()).toHaveTextContent('ex.com'))
    expect(chips()).not.toHaveTextContent('budget.xlsx')
  })

  it.each(['nothing', 'a draft'])('left with %s: a panel closed with no words drops what it found, one with words keeps it', async left => {
    fx.attends = false
    finds(BOTH)
    await summoned()
    if (left === 'a draft') type('rewrite')
    vi.useFakeTimers()
    act(() => { goes(); fireEvent.blur(field(), { relatedTarget: null }) })
    expect(api.forgetDesktopAgentContext).not.toHaveBeenCalled()
    // The attention ends first, and then the time runs.
    for (let i = 0; i < 2; i += 1) act(() => { vi.advanceTimersByTime(FORGET_AFTER_MS) })
    expect(vi.mocked(api.forgetDesktopAgentContext).mock.calls).toEqual(left === 'nothing' ? [[1]] : [])
  })

  it('while only sub-agents work the field takes a request too: the keys coming back read again, and it carries the chips', async () => {
    const run = { state: 'running', reason: '', target_app: 'Notes' } as const
    finds(BOTH)
    const view = mount(state('running'))
    await viewIs('island')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('Two helpers are on it.') })) })
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('running'), run: { ...run, helpers: true } }) })
    await viewIs('island')
    act(goes)
    act(comesBack)
    await waitFor(() => expect(chips()).toHaveTextContent('budget.xlsx'))
    await painted()
    // One sub-agent reported: the chat's own turn takes words as guidance, which carries nothing.
    act(() => { view.store.dispatch(startServerTurn({ slot: SLOT, epoch: view.store.getState().chat.runEpoch?.[SLOT] ?? 0 })) })
    await waitFor(() => expect(chips()).toBeNull())
    const before = calls.filter(call => call === 'summon').length
    act(goes)
    act(comesBack)
    expect(calls.filter(call => call === 'summon')).toHaveLength(before)
    act(() => { view.store.dispatch(syncSlotRunningFromServer({ slot: SLOT, running: false, stopping: false })) })
    await waitFor(() => expect(chips()).toHaveTextContent('budget.xlsx'))
    act(goes)
    act(comesBack)
    await waitFor(() => expect(calls.filter(call => call === 'summon')).toHaveLength(before + 1))
    await painted()
    await sends()
    expect(api.askDesktopAgent).toHaveBeenCalledExactlyOnceWith(false, expect.any(String), undefined, BOTH)
  })

  it('opening the run while only sub-agents work reads the app again, though the panel kept the keys', async () => {
    finds(BOTH)
    fx.attends = false
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('running'), run: { state: 'running', reason: '', target_app: 'Notes', helpers: true } }) })
    expect(calls).not.toContain('summon')
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ askFirst: true })))
    fireEvent.click(screen.getByTestId('desktop-agent-orb'))
    await viewIs('island')
    await waitFor(() => expect(chips()).toHaveTextContent('budget.xlsx'))
    await painted()
    await sends('summarize this selection')
    expect(api.askDesktopAgent).toHaveBeenCalledExactlyOnceWith(false, expect.any(String), undefined, BOTH)
  })

  it('what a send finds and the panel never showed is not named', async () => {
    finds(BOTH)
    await summoned()
    // The person goes to another app and the panel asks from there.
    act(goes)
    finds({ id: 'c2', selection: true, document: '', read: 2 })
    await sends()
    expect(api.askDesktopAgent).toHaveBeenCalledExactlyOnceWith(false, expect.any(String), undefined, BOTH)
  })
})

describe('desktop agent panel: a request that was not sent', () => {
  it.each([[false, 'its chips back'], [true, 'nothing with it: the person had taken one out']])('one taken out: %s, and the retry has %s', async taken => {
    finds(BOTH)
    await summoned()
    if (taken) leaveOut('budget.xlsx')
    finds({ ...BOTH, id: 'c2', read: 2 })
    fx.sendTurn.mockResolvedValue({ status: 'refused', reason: 'no' })
    await sends()
    await waitFor(() => expect(field()).toHaveValue('rewrite this'))
    if (taken) expect(chips()).toBeNull()
    else await waitFor(() => expect(chips()).toHaveTextContent('budget.xlsx'))
  })
})

describe('desktop agent panel: text nobody saw', () => {
  it.each([[false, 'stays out'], [true, 'goes along']])('chips on screen: %s, and what goes along %s', async seen => {
    fx.attends = seen
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    finds(BOTH)
    await summoned()
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ listening: true })))
    expect(Boolean(chips())).toBe(seen)
    act(() => { fx.host?.setInput('Kiro, rewrite this'); fx.host?.onAutoSubmit() })
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalled())
    expect(api.askDesktopAgent).toHaveBeenCalledExactlyOnceWith(false, expect.any(String), undefined, ...(seen ? [BOTH] : []))
  })
})

describe('desktop agent panel: pointing at the icon while it listens', () => {
  it('shows what is selected now, so it goes with the next words', async () => {
    fx.attends = false
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    finds()
    await summoned()
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ listening: true })))
    act(goes)
    finds(BOTH)
    fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
    await waitFor(() => expect(chips()).toHaveTextContent('budget.xlsx'))
  })
})
