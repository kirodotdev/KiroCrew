/**
 * The desktop agent's panel while nobody attends to it: one icon in every
 * state, with no field, button or card, and no way to lose something by it. While
 * a run is live one line stands beside it: what it does, or that it waits. Stop still answers the shortcut pressed again and the menu
 * bar in every live state; a send that was refused leaves a mark, never the
 * resting icon; nothing moves under reduced motion or while the panel is
 * hidden. When the person attends is `useAttention.test.tsx`'s, what each mark
 * means `orbRuling.test.ts`'s.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { bridge, endDesktopAgentPageCase, enter, field, fx, iconRuns, installBridge, mount, panel, panelHidden, panelShown, ready, reply, resetDesktopAgentPageCase, sendDispatched, sendFailed, shellStop, shortcut, SLOT, state, tool, type, viewIs } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { appendSlotMessage, clearQuestionCard, clearSlotCache, setQuestionCard, setQuestionNotice } from '../../store/chatSlice'
import { i18nT } from '../../i18n/t'
import DesktopAgentPage from './DesktopAgentPage'
import { REVEAL_IN_MS } from './useAttention'
import { INPUT_MODE_STORAGE_KEY } from './useDesktopAgentPanel'

const CARD = { role: 'permission', content: 'Click in Notes', cls: 'msg msg-p', meta: { approval_id: 'ap-1', tool_call_id: 'call-1' } }
const QUESTIONS = [{ question: 'Which note?', options: [{ label: 'Groceries' }] }]
type View = ReturnType<typeof mount>
const ringIs = (ring: string) => waitFor(() => expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-ring', ring))
const mark = () => screen.queryByTestId('desktop-agent-icon-mark')?.dataset.mark
const life = () => screen.getByTestId('desktop-agent-ghost-body').dataset.desktopAgentLife
/** The approval hook says *approval* from now on. */
const tells = (view: View, approval: typeof fx.approval) => { fx.approval = approval; view.rerender(<DesktopAgentPage />) }
/** One icon: its button alone, and beside it no words, or the one *line* of a live run. */
function onlyTheIcon(line?: string) {
  expect(panel()).toHaveAttribute('data-view', line === undefined ? 'orb' : 'mark')
  const shown = [...screen.getByTestId('desktop-agent-frame').querySelectorAll('button, input, textarea, [role="alert"], [data-card]')]
  expect(shown.map(el => (el as HTMLElement).dataset.testid)).toEqual(['desktop-agent-orb'])
  const face = document.querySelector('[data-desktop-agent-face]') as HTMLElement
  expect(face.textContent).toBe(line ?? '')
}

beforeEach(() => {
  resetDesktopAgentPageCase()
  fx.sendTurn.mockReset().mockImplementation(sendDispatched)
  fx.attends = false
  localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
})

afterEach(() => {
  endDesktopAgentPageCase()
})

/** A run whose next step waits while the person types or clicks in Notes. */
const WAITS = { run: { state: 'running', reason: '', target_app: 'Notes', waits_in: 'Notes' } } as const

/** Each live state, as the icon shows it. */
const LIVE: [string, string, (view: View) => void, string][] = [
  ['at work', 'working', () => {}, 'Working in Calculator'],
  ['paused', 'paused', view => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('paused')) }, 'Paused'],
  ['with an approval waiting', 'attention', view => {
    view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') }))
    view.store.dispatch(appendSlotMessage({ slot: SLOT, message: CARD }))
  }, 'Needs your OK'],
  ['with a question waiting', 'attention', view => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: QUESTIONS })) }, 'Has a question'],
  ['waiting while the person uses its app', 'waiting', view => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running', WAITS)) }, 'Waiting while you use Notes'],
]

describe('the icon: a live run', () => {
  it.each(LIVE)('%s, is one icon and its line, and the shortcut pressed again stops the run', async (_what, ring, becomes, line) => {
    const view = mount(state('running'))
    await iconRuns()
    act(() => { becomes(view) })
    await ringIs(ring)
    onlyTheIcon(line)
    act(() => shortcut())
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    expect(api.summonDesktopAgent).not.toHaveBeenCalled()
  })

  it.each(LIVE)('%s, the menu bar\'s Stop stops the panel, with no face opened for it', async (_what, ring, becomes) => {
    const view = mount(state('running'))
    await iconRuns()
    act(() => { becomes(view) })
    await ringIs(ring)
    // The shell offers its Stop for as long as the panel reports a live run.
    expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: true }))
    act(() => shellStop())
    await ringIs('stopping')
    onlyTheIcon('Stopping')
  })

  it.each(LIVE.flatMap(([what, ring, becomes]) => [
    [what, 'pointed at', ring, becomes, () => { fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' }) }],
    [what, 'pressed', ring, becomes, () => { fireEvent.click(screen.getByTestId('desktop-agent-orb')) }],
  ] as const))('%s, the icon %s brings Stop, the first control in view', async (_what, _how, ring, becomes, act_) => {
    const view = mount(state('running'))
    await iconRuns()
    act(() => { becomes(view) })
    await ringIs(ring)
    act_()
    const stop = await screen.findByTestId('desktop-agent-stop')
    const face = stop.closest('[data-desktop-agent-face]') as HTMLElement
    expect(face.querySelector('button')).toBe(stop)
    fireEvent.click(stop)
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
  })

  it('a run that waits by itself looks like no pause: its own mark, ring and pose, then the one at work again', async () => {
    const view = mount(state('running', WAITS))
    await ringIs('waiting')
    expect(mark()).toBe('waiting')
    expect(life()).toBe('none')
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'idle')
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Waiting while you use Notes')
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('paused')) })
    await ringIs('paused')
    await waitFor(() => expect(mark()).toBe('paused'))
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await ringIs('working')
    await waitFor(() => expect(mark()).toBeUndefined())
  })

  it('a request still on its way stops by the shortcut too, and its words come back, marked on the icon', async () => {
    let answer: (value: { ok: boolean; slot: string; session_key: string }) => void = () => {}
    vi.spyOn(api, 'askDesktopAgent').mockImplementation(() => new Promise(resolve => { answer = resolve as typeof answer }))
    mount(state('idle'))
    await ready()
    act(() => shortcut())
    await viewIs('pill')
    type('open Notes')
    enter()
    await ringIs('sending')
    onlyTheIcon('Working')
    await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledTimes(1))
    act(() => shortcut())
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalled())
    await act(async () => { answer({ ok: true, slot: SLOT, session_key: 'session-1' }) })
    await waitFor(() => expect(panel()).toHaveAttribute('data-live', 'false'))
    expect(fx.sendTurn).not.toHaveBeenCalled()
    await waitFor(() => expect(mark()).toBe('draft'))
  })
})

describe('the icon: nothing is lost', () => {
  it('a send that was refused leaves the warning, never the resting icon, and its words and reason on a hover', async () => {
    fx.sendTurn.mockImplementation(async () => ({ status: 'transport-error', body: {} }))
    mount(state('idle'))
    await ready()
    act(() => shortcut())
    await viewIs('pill')
    type('open Notes')
    enter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(panel()).toHaveAttribute('data-live', 'false'))
    await waitFor(() => expect(mark()).toBe('warning'))
    onlyTheIcon()
    // Heard on the icon; on the face the notice says itself.
    expect(screen.getByTestId('desktop-agent-note-said')).toHaveTextContent(sendFailed())
    fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
    await viewIs('pill')
    expect(screen.getByTestId('desktop-agent-note-said')).toBeEmptyDOMElement()
    expect(field()).toHaveValue('open Notes')
    expect(screen.getByTestId('desktop-agent-error')).toHaveTextContent(sendFailed())
  })

  it.each([
    ['an approval', LIVE[2], 'Click in Notes'],
    ['a question', LIVE[3], QUESTIONS[0].question],
  ] as const)('%s that waits is heard on the icon, with no face opened', async (_what, [, ring, becomes, line], words) => {
    fx.approval = { approvalLabel: 'Click in Notes' }
    const view = mount(state('running'))
    await iconRuns()
    act(() => { becomes(view) })
    await ringIs(ring)
    onlyTheIcon(line)
    expect(mark()).toBe('needs')
    expect(screen.getByTestId('desktop-agent-card-said')).toHaveTextContent(words)
  })

  it.each([
    ['restored', undefined],
    ['release_failed', 'warning'],
  ] as const)('what is left of a question that went (%s) is something to read, not something to answer, and a warning only for a failure', async (kind, shows) => {
    const view = mount(state('running'))
    await iconRuns()
    act(() => { view.store.dispatch(setQuestionNotice({ slot: SLOT, message: 'Your answer is back in the field.', kind })) })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-note-said')).not.toBeEmptyDOMElement())
    expect(mark()).toBe(shows)
    expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-ring', 'working')
    expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ tray: 'rest' }))
    expect(screen.getByTestId('desktop-agent-note-said')).toHaveTextContent('Your answer is back in the field.')
  })

  it('a shortcut that reaches the page before the shell says the panel shows still opens the field', async () => {
    mount(state('idle'))
    await ready()
    act(() => panelHidden())
    act(() => shortcut())
    act(() => panelShown())
    await viewIs('pill')
    expect(document.activeElement).toBe(field())
  })

  it('the field is there for the first words, while the window still takes its size', async () => {
    fx.placed = false
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(document.activeElement).toBe(field()))
  })

  it('the icon is the same button on every face, and stays where it is', async () => {
    const view = mount(state('running'))
    await iconRuns()
    const icon = screen.getByTestId('desktop-agent-icon')
    const button = screen.getByTestId('desktop-agent-orb')
    const stays = () => {
      expect(screen.getByTestId('desktop-agent-icon')).toBe(icon)
      expect(screen.getByTestId('desktop-agent-orb')).toBe(button)
      expect(screen.getByTestId('desktop-agent-frame').firstElementChild).toBe(icon)
      expect(screen.getByTestId('desktop-agent-surface')).not.toContainElement(icon)
    }
    stays()
    fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
    await viewIs('island')
    stays()
    act(() => { LIVE[2][2](view) })
    await screen.findByTestId('desktop-agent-approval')
    stays()
  })

  it('with the microphone on, a screen reader hears that a run did not get done, not only its last step', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    const view = mount(state('idle'))
    await ready()
    act(() => shortcut())
    await waitFor(() => expect(mark()).toBe('mic'))
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await ringIs('working')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'tool', content: 'Refused: computer_click', cls: 'msg msg-t', meta: { tool_call_id: 'call-1' } } as never }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle'))
    })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-step-said')).toHaveTextContent('Not done · Click in Notes'))
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Listening')
  })

  it('a card that waits shows its mark also while the run is paused, and holds still', async () => {
    const view = mount(state('running'))
    await iconRuns()
    act(() => { LIVE[2][2](view) })
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('paused')) })
    await waitFor(() => expect(mark()).toBe('needs'))
    expect(life()).toBe('none')
  })

  it('an answer that did not land is heard on the icon, whose card still waits', async () => {
    fx.approval = { approvalLabel: 'Click in Notes', approvalNotice: 'failed', approvalNoticeKind: 'error' }
    const view = mount(state('running'))
    await iconRuns()
    act(() => { LIVE[2][2](view) })
    await ringIs('attention')
    expect(screen.getByTestId('desktop-agent-note-said')).toHaveTextContent(i18nT('desktopAgent.panel.answer_not_sent'))
  })

  it('says that the microphone is on also during a run, whose words the status line says', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    const view = mount(state('idle'))
    await ready()
    act(() => shortcut())
    await waitFor(() => expect(mark()).toBe('mic'))
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await ringIs('working')
    expect(mark()).toBe('mic')
    expect(screen.getByTestId('desktop-agent-orb')).toHaveAccessibleName('Ask Kiro Crew')
    expect(screen.getByTestId('desktop-agent-orb')).toHaveAccessibleDescription('Listening')
  })

  it.each([
    ['status', 'That request is no longer pending.'],
    ['settled', 'Approved by Sam'],
  ] as const)('a request that went without this answer (%s) is heard once on the icon, with no warning, and is there on the look', async (kind, gone) => {
    const view = mount(state('running'))
    await iconRuns()
    tells(view, { approvalNotice: gone, approvalNoticeKind: kind })
    expect(screen.getByTestId('desktop-agent-note-said')).toHaveTextContent(gone)
    expect(mark()).toBeUndefined()
    const frame = screen.getByTestId('desktop-agent-frame')
    fireEvent.pointerEnter(frame, { pointerType: 'mouse' })
    await viewIs('island')
    expect(within(frame).getByTestId('desktop-agent-approval-status')).toHaveTextContent(gone)
    expect(screen.queryByTestId('desktop-agent-approval-error')).toBeNull()
    fireEvent.pointerLeave(frame, { pointerType: 'mouse' })
    await viewIs('mark')
    // It still stands, and was read: not said again. The next one is.
    expect(screen.getByTestId('desktop-agent-note-said')).toBeEmptyDOMElement()
    tells(view, { approvalNotice: 'Rejected by Kim', approvalNoticeKind: 'settled' })
    expect(screen.getByTestId('desktop-agent-note-said')).toHaveTextContent('Rejected by Kim')
  })

  it('an answer that failed is a warning for as long as its notice stands, in the panel\'s own words', async () => {
    const view = mount(state('running'))
    await iconRuns()
    act(() => { LIVE[2][2](view) })
    await ringIs('attention')
    tells(view, { approvalLabel: 'Click in Notes', approvalNotice: 'See the console for details.', approvalNoticeKind: 'error' })
    expect(screen.getByTestId('desktop-agent-note-said')).toHaveTextContent(i18nT('desktopAgent.panel.answer_not_sent'))
    act(() => { view.store.dispatch(clearSlotCache(SLOT)) })
    await waitFor(() => expect(mark()).toBe('warning'))
    tells(view, {})
    await waitFor(() => expect(mark()).toBeUndefined())
  })

  it('the clock of a notice waits while only the icon and its line show, and runs while a face can show it', async () => {
    const view = mount(state('running'))
    await iconRuns()
    expect(fx.noticeWaits).toBe(true)
    const frame = screen.getByTestId('desktop-agent-frame')
    fireEvent.pointerEnter(frame, { pointerType: 'mouse' })
    await viewIs('island')
    tells(view, { approvalNotice: 'Approved by Sam', approvalNoticeKind: 'settled' })
    await viewIs('island')
    await waitFor(() => expect(fx.noticeWaits).toBe(false))
    fireEvent.pointerLeave(frame, { pointerType: 'mouse' })
    await viewIs('mark')
    expect(fx.noticeWaits).toBe(true)
  })

  it('another chat starts with no notice of the one before', async () => {
    const view = mount(state('running'))
    await iconRuns()
    fx.setApprovalNotice.mockClear()
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('running'), slot: 'desktop-2', session_key: 'session-2' }) })
    await waitFor(() => expect(fx.setApprovalNotice).toHaveBeenCalledWith(null))
  })

  it.each([
    ['status', 'Rejected by Sam', 'done', 'desktop-agent-approval-status', 'desktop-agent-approval-error'],
    ['error', 'failed', 'done', 'desktop-agent-approval-error', 'desktop-agent-approval-status'],
  ] as const)('on a run that ended, an unseen %s notice is under its reply, as what it is', async (kind, notice, ended, shown, not) => {
    const view = mount(state('running'))
    await iconRuns()
    fx.approval = { approvalNotice: <>{notice}</>, approvalNoticeKind: kind }
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle', { run: { state: 'idle', reason: 'done', target_app: '' } }))
    })
    await ringIs(ended)
    fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
    await viewIs('island')
    expect(screen.getByTestId(shown)).toHaveTextContent(kind === 'error' ? i18nT('desktopAgent.panel.answer_not_sent') : notice)
    expect(screen.queryByTestId(not)).toBeNull()
  })

  it('a step left to the person: the bell, no warning, until it was seen; the hover says all of it', async () => {
    const view = mount(state('running'))
    await iconRuns()
    const said = 'I filled in the form. '.repeat(12).trim()
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { ...reply(said), meta: { ending: 'needs-you' } } }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle', { run: { state: 'idle', reason: 'done', target_app: '' } }))
    })
    await ringIs('attention')
    onlyTheIcon()
    expect(mark()).toBe('needs')
    expect(life()).toBe('none')
    const frame = screen.getByTestId('desktop-agent-frame')
    fireEvent.pointerEnter(frame, { pointerType: 'mouse' })
    await viewIs('island')
    expect(screen.getByTestId('desktop-agent-reply')).toHaveTextContent(said)
    fireEvent.pointerLeave(frame, { pointerType: 'mouse' })
    await viewIs('orb')
    expect(mark()).toBeUndefined()
  })

  it('a run that ends while the microphone is blocked stays an ending nobody has seen', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    bridge.getMicStatus.mockResolvedValue('denied')
    const view = mount(state('idle'))
    act(() => shortcut())
    await screen.findByTestId('desktop-agent-allow-mic')
    act(() => { window.dispatchEvent(new Event('blur')) })
    await waitFor(() => expect(panel()).toHaveAttribute('data-view', 'orb'))
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await iconRuns()
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('Written.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle', { run: { state: 'idle', reason: 'done', target_app: '' } }))
    })
    await waitFor(() => expect(mark()).toBe('done'))
    onlyTheIcon()
  })

  it.each(LIVE.slice(2, 4))('%s as the run ends keeps its line, until the person has answered', async (_what, ring, becomes, line) => {
    const view = mount(state('running'))
    await iconRuns()
    act(() => { becomes(view) })
    await ringIs(ring)
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle')) })
    await waitFor(() => expect(panel()).toHaveAttribute('data-live', 'false'))
    onlyTheIcon(line)
    act(() => { view.store.dispatch(clearSlotCache(SLOT)); view.store.dispatch(clearQuestionCard({ slot: SLOT })) })
    await viewIs('orb')
    onlyTheIcon()
  })

  it('another request with the same words is said again', async () => {
    fx.approval = { approvalLabel: 'Click in Notes', approvalKey: 'ap-1' }
    const view = mount(state('running'))
    await iconRuns()
    act(() => { LIVE[2][2](view) })
    const said = () => screen.getByTestId('desktop-agent-card-said').firstElementChild
    await waitFor(() => expect(said()).toHaveTextContent('Click in Notes'))
    const first = said()
    fx.approval = { approvalLabel: 'Click in Notes', approvalKey: 'ap-2' }
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-2') })) })
    expect(said()).toHaveTextContent('Click in Notes')
    expect(said()).not.toBe(first)
  })

  it('a card of several questions comes back at the question the person was reading', async () => {
    const view = mount(state('running'))
    await iconRuns()
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: [...QUESTIONS, { question: 'Which day?', options: [{ label: 'Today' }] }, { question: 'Which list?', options: [{ label: 'Food' }] }] })) })
    await ringIs('attention')
    const frame = screen.getByTestId('desktop-agent-frame')
    fireEvent.pointerEnter(frame, { pointerType: 'mouse' })
    fireEvent.click(await screen.findByRole('button', { name: 'Next question' }))
    expect(screen.getByTestId('compact-question-text')).toHaveTextContent('Which day?')
    fireEvent.pointerLeave(frame, { pointerType: 'mouse' })
    await viewIs('mark')
    fireEvent.pointerEnter(frame, { pointerType: 'mouse' })
    expect(await screen.findByTestId('compact-question-text')).toHaveTextContent('Which day?')
  })

  it.each([
    ['is not allowed the microphone', () => { installBridge('not-determined') }, 'desktop-agent-allow-mic'],
    ['has voice off', () => { fx.sttReady = false }, 'desktop-agent-voice-off'],
  ] as const)('the voice shortcut of an app that %s opens the step that says so, each time', async (_what, prepare, step) => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    prepare()
    mount(state('idle'))
    await ready()
    act(() => shortcut())
    expect(await screen.findByTestId(step)).toBeInTheDocument()
    fireEvent.blur(window)
    await viewIs('orb')
    act(() => shortcut())
    expect(await screen.findByTestId(step)).toBeInTheDocument()
  })

  it.each([['granted', 'Allowed for this session'], ['rejected', 'Denied once']] as const)('the receipt of the person\'s own answer (%s) is heard on the icon, and waits for no one', async (kind, receipt) => {
    fx.approval = { approvalNotice: receipt, approvalNoticeKind: kind }
    const view = mount(state('running'))
    await iconRuns()
    expect(mark()).toBeUndefined()
    expect(screen.getByTestId('desktop-agent-note-said')).toHaveTextContent(receipt)
    fx.approval = {}
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') })) })
    expect(screen.getByTestId('desktop-agent-note-said')).toBeEmptyDOMElement()
    fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
    await viewIs('island')
  })

  it('on an older shell, whose window keeps its center, a hover opens nothing over a run: a press does', async () => {
    delete (bridge as { pinsPanelOrigin?: boolean }).pinsPanelOrigin
    mount(state('running'))
    await iconRuns()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
      act(() => { vi.advanceTimersByTime(REVEAL_IN_MS) })
      onlyTheIcon('Working in Calculator')
    } finally {
      vi.useRealTimers()
    }
    fireEvent.click(screen.getByTestId('desktop-agent-orb'))
    await viewIs('island')
  })

  it('a step of a run is neither shown nor said: the line stays as it is', async () => {
    const view = mount(state('running'))
    await iconRuns()
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') })) })
    onlyTheIcon('Working in Calculator')
    expect(screen.getByTestId('desktop-agent-step-said')).toBeEmptyDOMElement()
    fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
    await viewIs('island')
    expect(panel()).not.toHaveTextContent('Click')
    expect(screen.getByTestId('desktop-agent-now')).toHaveTextContent('Working in Calculator')
  })

  it('a microphone that is on shows on the icon, and its stop on a hover', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    mount(state('idle'))
    await ready()
    act(() => shortcut())
    await waitFor(() => expect(mark()).toBe('mic'))
    onlyTheIcon()
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Listening')
    fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
    expect(await screen.findByTestId('desktop-agent-stop-listening')).toBeInTheDocument()
  })

  it('a voice that failed shows the warning, and its reason on a hover', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    mount(state('idle'))
    await ready()
    act(() => shortcut())
    await waitFor(() => expect(mark()).toBe('mic'))
    act(() => { fx.voiceError = 'The microphone stopped.'; fx.setRecording?.(false) })
    await waitFor(() => expect(mark()).toBe('warning'))
    onlyTheIcon()
    fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
    expect(await screen.findByTestId('desktop-agent-voice-error')).toHaveTextContent('The microphone stopped.')
  })
})

describe('the icon: its motion', () => {
  it('stops while the panel is hidden, and goes on as it shows', async () => {
    mount(state('running'))
    await iconRuns()
    expect(life()).toBe('work')
    act(() => panelHidden())
    expect(life()).toBe('none')
    expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-still', 'true')
    act(() => panelShown())
    expect(life()).toBe('work')
  })

  it('at rest it is alive with a light around its edge, and hidden it is not', async () => {
    mount(state('idle'))
    await ready()
    expect(life()).toBe('rest')
    expect(screen.getByTestId('desktop-agent-light')).toBeInTheDocument()
    act(() => panelHidden())
    expect(life()).toBe('none')
  })

  it('under reduced motion every state has its own still form', async () => {
    vi.spyOn(window, 'matchMedia').mockImplementation(query => ({ matches: query.includes('reduce'), media: query, onchange: null, addEventListener: () => {}, removeEventListener: () => {}, addListener: () => {}, removeListener: () => {}, dispatchEvent: () => false }))
    const view = mount(state('running'))
    await iconRuns()
    for (const [, ring, becomes] of LIVE) {
      act(() => { becomes(view) })
      await ringIs(ring)
      expect(life()).toBe('none')
      expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-still', 'true')
      if (ring === 'attention') break
    }
    expect(mark()).toBe('needs')
  })
})
