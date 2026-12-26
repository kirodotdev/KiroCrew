/**
 * The desktop agent's panel while nobody attends to it: one icon in every
 * state, with no word, field, button on the screen or card, and no way to lose
 * something by it. Stop still answers the shortcut pressed again and the menu
 * bar in every live state; a send that was refused leaves a mark, never the
 * resting icon; nothing moves under reduced motion or while the panel is
 * hidden. When the person attends is `useAttention.test.tsx`'s, what each mark
 * means `orbRuling.test.ts`'s.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { bridge, endDesktopAgentPageCase, enter, field, fx, iconRuns, mount, panel, panelHidden, panelShown, ready, resetDesktopAgentPageCase, sendDispatched, sendFailed, shellStop, shortcut, SLOT, state, tool, type, viewIs } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { appendSlotMessage, setQuestionCard, setQuestionNotice } from '../../store/chatSlice'
import { i18nT } from '../../i18n/t'
import { actOf } from './desktopAgentActs'
import { INPUT_MODE_STORAGE_KEY } from './useDesktopAgentPanel'

const CARD = { role: 'permission', content: 'Click in Notes', cls: 'msg msg-p', meta: { approval_id: 'ap-1', tool_call_id: 'call-1' } }
const QUESTIONS = [{ question: 'Which note?', options: [{ label: 'Groceries' }] }]
type View = ReturnType<typeof mount>
const ringIs = (ring: string) => waitFor(() => expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-ring', ring))
const mark = () => screen.queryByTestId('desktop-agent-icon-mark')?.dataset.mark
const life = () => screen.getByTestId('desktop-agent-ghost-body').dataset.desktopAgentLife
/** One icon: the orb's button alone, and beside it only what a screen reader and Tab reach. */
function onlyTheIcon() {
  expect(panel()).toHaveAttribute('data-view', 'orb')
  const face = document.querySelector('[data-desktop-agent-face]') as HTMLElement
  const shown = [...face.querySelectorAll('button, input, textarea, [role="alert"], [data-card]')].filter(el => !el.classList.contains('sr-only'))
  expect(shown.map(el => (el as HTMLElement).dataset.testid)).toEqual(['desktop-agent-orb'])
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

/** Each live state, as the icon shows it. */
const LIVE: [string, string, (view: View) => void][] = [
  ['at work', 'working', () => {}],
  ['paused', 'paused', view => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('paused')) }],
  ['with an approval waiting', 'attention', view => {
    view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') }))
    view.store.dispatch(appendSlotMessage({ slot: SLOT, message: CARD }))
  }],
  ['with a question waiting', 'attention', view => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: QUESTIONS })) }],
]

describe('the icon: a live run', () => {
  it.each(LIVE)('%s, is one icon, and the shortcut pressed again stops the run', async (_what, ring, becomes) => {
    const view = mount(state('running'))
    await iconRuns()
    act(() => { becomes(view) })
    await ringIs(ring)
    onlyTheIcon()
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
    onlyTheIcon()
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
    onlyTheIcon()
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
  ] as const)('%s that waits is heard on the icon, with no face opened', async (_what, [, ring, becomes], words) => {
    fx.approval = { approvalLabel: 'Click in Notes' }
    const view = mount(state('running'))
    await iconRuns()
    act(() => { becomes(view) })
    await ringIs(ring)
    onlyTheIcon()
    expect(mark()).toBe('needs')
    expect(screen.getByTestId('desktop-agent-card-said')).toHaveTextContent(words)
  })

  it('what is left of a question that went is something to read, not something to answer', async () => {
    const view = mount(state('running'))
    await iconRuns()
    act(() => { view.store.dispatch(setQuestionNotice({ slot: SLOT, message: 'Your answer is back in the field.' })) })
    await waitFor(() => expect(mark()).toBe('warning'))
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

  it('the icon of a run is one with the row\'s orb, so a click on its copy as the row comes opens the run', async () => {
    mount(state('running'))
    await iconRuns()
    const icon = actOf(screen.getByTestId('desktop-agent-orb'))
    fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
    await viewIs('mark')
    expect(actOf(screen.getByTestId('desktop-agent-mark'))).toBe(icon)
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

  it('a card that waits calls also while the run is paused', async () => {
    const view = mount(state('running'))
    await iconRuns()
    act(() => { LIVE[2][2](view) })
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('paused')) })
    await waitFor(() => expect(mark()).toBe('needs'))
    expect(life()).toBe('call')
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
    expect(screen.getByTestId('desktop-agent-orb')).toHaveAccessibleName('Steps')
    expect(screen.getByTestId('desktop-agent-orb')).toHaveAccessibleDescription('Listening')
  })

  it('an answer the request no longer waited for stays on the icon, past its eight seconds, until it was read', async () => {
    const gone = 'That request is no longer pending.'
    fx.approval = { approvalNotice: gone, approvalNoticeKind: 'status' }
    const view = mount(state('running'))
    await waitFor(() => expect(mark()).toBe('warning'))
    expect(screen.getByTestId('desktop-agent-note-said')).toHaveTextContent(gone)
    fx.approval = {}
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') })) })
    expect(mark()).toBe('warning')
    expect(screen.getByTestId('desktop-agent-note-said')).toHaveTextContent(gone)
    const frame = screen.getByTestId('desktop-agent-frame')
    fireEvent.pointerEnter(frame, { pointerType: 'mouse' })
    // The run's row has no room for it: the opened run does.
    await viewIs('island')
    expect(within(frame).getByText(gone)).toBeInTheDocument()
    fireEvent.pointerLeave(frame, { pointerType: 'mouse' })
    await viewIs('orb')
    expect(mark()).toBeUndefined()
    expect(screen.getByTestId('desktop-agent-note-said')).toBeEmptyDOMElement()
  })

  it('an answer that went through leaves no warning', async () => {
    fx.approval = { approvalNotice: 'Allowed', approvalNoticeKind: 'granted' }
    mount(state('running'))
    await iconRuns()
    expect(mark()).toBeUndefined()
  })

  it('on an older shell, whose window keeps its center, a hover opens nothing over a run: a press does', async () => {
    delete (bridge as { pinsPanelOrigin?: boolean }).pinsPanelOrigin
    mount(state('running'))
    await iconRuns()
    fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 200)) })
    onlyTheIcon()
    fireEvent.click(screen.getByTestId('desktop-agent-orb'))
    await viewIs('island')
  })

  it('a step with the same words as the one before is said again', async () => {
    const view = mount(state('running'))
    await iconRuns()
    const said = () => screen.getByTestId('desktop-agent-step-said').firstElementChild
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') })) })
    const first = said()
    expect(first).toHaveTextContent('Click in Notes')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-2') })) })
    expect(said()).toHaveTextContent('Click in Notes')
    expect(said()).not.toBe(first)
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

  it('at rest it floats with a light around its edge, hidden or under reduced motion neither moves', async () => {
    mount(state('idle'))
    await ready()
    expect(life()).toBe('rest')
    expect(document.querySelector('[data-desktop-agent-blink]')).not.toBeNull()
    act(() => panelHidden())
    expect(life()).toBe('none')
    expect(document.querySelector('[data-desktop-agent-blink]')).toBeNull()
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
