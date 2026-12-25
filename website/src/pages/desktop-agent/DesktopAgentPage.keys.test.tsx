/**
 * The keys in the desktop agent panel when a control that has them leaves the
 * screen or turns off, with its own press, with the change that press makes
 * or with a change in the run (`useFocusCarry`): they land on a control of
 * the face on screen, never on the page. On the run's face and the opened
 * run's head row, the control that takes the slot takes them, else the orb:
 * Pause gives them to Resume, Send what you said to the slot's next control,
 * and kept words that take the slot never take them. The orb that opens or
 * closes the run gives them to the orb of the face it opens. A Send gives
 * them to the field, else to the orb; New and an orb that leaves the voice
 * give them to the field. A card's control gives them to the card's answer
 * that commits nothing while the card stays, and to the orb once it goes; a
 * card that comes takes none, and the keys wait for the face after it. A
 * question's Next or arrow that turns off gives them to an arrow that is on.
 * The grants card's controls give them to the field, as soon as one turns
 * off. Keys the panel carries to an ending's orb neither hold its time to
 * hide nor see it; the person's own Tab there does both. Each press here is
 * a key's, the Tab that brought the keys then Enter, which a button takes as
 * a click, unless the test says a pointer pressed. The field's own carry and
 * the input switch's are `DesktopAgentPage.orb.test.tsx`'s; a run row's
 * controls are `DesktopAgentOrb.test.tsx`'s.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { bridge, endDesktopAgentPageCase, fx, mount, openIsland, panelHidden, panelShown, press, ready, reply, resetDesktopAgentPageCase, shortcut, SLOT, state, tool, type, viewIs } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { appendSlotMessage, resolveNativeApprovalRows, setQuestionCard, setVoicePlaying, startServerTurn } from '../../store/chatSlice'
import { i18nT } from '../../i18n/t'
import { INPUT_MODE_STORAGE_KEY } from './useDesktopAgentPanel'
import DesktopAgentPage from './DesktopAgentPage'
import { carryAs, useFocusCarry } from './useFocusCarry'

const CARD = { role: 'permission', content: 'Click in Notes', cls: 'msg msg-p', meta: { approval_id: 'ap-1', tool_call_id: 'call-1' } }
const QUESTIONS = [{ question: 'Which note?', options: [{ label: 'Groceries' }, { label: 'Work' }] }]
const TWO_QUESTIONS = [...QUESTIONS, { question: 'Which list?', options: [{ label: 'Today' }, { label: 'Later' }] }]

beforeEach(() => {
  resetDesktopAgentPageCase()
  // Two tests here answer these; the reset in this file keeps each answer to its own test.
  fx.handleApprovalAction.mockReset()
  fx.setApprovalNotice.mockReset()
  localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
})

afterEach(() => {
  delete window.computerUseGrantAPI
  delete window.updateAPI
  fx.sendTurn.mockReset()
  endDesktopAgentPageCase()
})

/** A press by keys on *el*: the Tab that brought the keys there, then Enter. */
function keyPress(el: HTMLElement) {
  press({ key: 'Tab', code: 'Tab' })
  act(() => { el.focus() })
  expect(document.activeElement).toBe(el)
  fireEvent.keyDown(el, { key: 'Enter', code: 'Enter' })
  fireEvent.click(el)
}

/** The keys end on the control *id* of the face on screen, never on the page. */
async function keysOn(id: string) {
  await waitFor(() => {
    const now = document.activeElement as HTMLElement | null
    expect(now).not.toBe(document.body)
    expect(now?.dataset.testid).toBe(id)
    expect(now?.closest('[inert]')).toBeNull()
  })
}

/** A run, live in the State and in the chat. */
function runs(view: ReturnType<typeof mount>) {
  act(() => {
    view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running'))
    view.store.dispatch(startServerTurn({ slot: SLOT, epoch: 0 }))
  })
}

/** A hands-free session opened from the shortcut on an idle panel. */
async function openSession() {
  localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
  const view = mount(state('idle'))
  await ready()
  await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
  act(() => shortcut())
  await waitFor(() => expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening'))
  return view
}

/** Words the session heard and kept, not meant for the agent. */
async function keepWords() {
  act(() => {
    fx.host?.setInput('did you see the game')
    fx.host?.onAutoSubmit()
  })
  return await screen.findByTestId('desktop-agent-take-heard')
}

describe('desktop agent panel: the keys stay on the run\'s face', () => {
  it('a Tab into the working face reveals it with no Pause: Stop, then the orb', async () => {
    mount(state('running'))
    await viewIs('mark')
    press({ key: 'Tab', code: 'Tab' })
    act(() => { screen.getByTestId('desktop-agent-stop').focus() })
    const face = screen.getByTestId('desktop-agent-mark-face')
    await waitFor(() => expect(face).toHaveAttribute('data-revealed', 'true'))
    expect(screen.queryByTestId('desktop-agent-pause')).toBeNull()
    expect(within(face).getAllByRole('button').map(b => b.dataset.testid)).toEqual(['desktop-agent-stop', 'desktop-agent-mark'])
    // A lock over the panel ends the reveal, and the unlock does not bring it back.
    act(() => panelHidden())
    act(() => panelShown())
    expect(face).toHaveAttribute('data-revealed', 'false')
  })

  it('Resume gives them to the orb, once no control holds the slot', async () => {
    mount(state('paused'))
    await viewIs('mark')
    keyPress(await screen.findByTestId('desktop-agent-resume'))
    await waitFor(() => expect(api.resumeDesktopAgent).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-resume')).toBeNull())
    await keysOn('desktop-agent-mark')
  })

  it('Stop gives them to the orb as the run ends', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    // A step, so the run's face stays to show how it ended.
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) })) })
    keyPress(screen.getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-stop')).toBeNull())
    await keysOn('desktop-agent-mark')
  })

  it('Send what you said, in a session, gives them to Stop listening in its place', async () => {
    vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    const view = await openSession()
    runs(view)
    await viewIs('mark')
    keyPress(await keepWords())
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    await keysOn('desktop-agent-stop-listening')
  })

  it('kept words that come under Stop listening leave it the keys, never to Send what you said', async () => {
    vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    const view = await openSession()
    runs(view)
    await viewIs('mark')
    press({ key: 'Tab', code: 'Tab' })
    act(() => { within(screen.getByTestId('desktop-agent-chip')).getByTestId('desktop-agent-stop-listening').focus() })
    await keepWords()
    await keysOn('desktop-agent-stop-listening')
  })

  it('Stop listening gives them to the orb as the session closes', async () => {
    const view = await openSession()
    runs(view)
    await viewIs('mark')
    keyPress(within(screen.getByTestId('desktop-agent-chip')).getByTestId('desktop-agent-stop-listening'))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-stop-listening')).toBeNull())
    await keysOn('desktop-agent-mark')
  })
})

describe('desktop agent panel: the keys the panel carries to an ending\'s orb', () => {
  const DONE = { ...state('idle'), run: { state: 'idle' as const, reason: 'done', target_app: '' } }
  const STOPPED = state('stopped', { run: { state: 'stopped', reason: 'person', target_app: '' } })
  const face = () => screen.getByTestId('desktop-agent-mark-face')
  /** The menu bar item's face the newest state report carried. */
  const trayFace = () => (bridge.reportState.mock.calls.at(-1)?.[0] as { tray?: string } | undefined)?.tray

  /** A live run with a step, so the run's face stays to show how it ended. */
  async function runWithStep() {
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) })) })
    return view
  }

  /** The ending's time to hide runs out: the face fades, then the panel hides. */
  function fadesAndHides() {
    act(() => { vi.advanceTimersByTime(8_000) })
    expect(face()).toHaveAttribute('data-fading', 'true')
    expect(bridge.hidePanel).not.toHaveBeenCalled()
    act(() => { vi.advanceTimersByTime(300) })
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
  }

  it('Stop pressed with the pointer, which then leaves the face: the stopped face still fades and the panel hides', async () => {
    let answerStop: (s: typeof STOPPED) => void = () => {}
    vi.spyOn(api, 'stopDesktopAgent').mockImplementation(() => new Promise(resolve => { answerStop = resolve }))
    await runWithStep()
    const stop = screen.getByTestId('desktop-agent-stop')
    fireEvent.pointerEnter(face())
    fireEvent.pointerDown(stop, { pointerId: 1, button: 0 })
    act(() => { stop.focus() })
    fireEvent.click(stop)
    fireEvent.pointerLeave(face())
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      await act(async () => { answerStop(STOPPED) })
      act(() => { vi.advanceTimersByTime(0) })
      expect(face()).toHaveAttribute('data-ending', 'stopped')
      expect(document.activeElement).toBe(screen.getByTestId('desktop-agent-mark'))
      fadesAndHides()
    } finally {
      vi.useRealTimers()
    }
  })

  it('Stop, which a Tab gave the keys, leaves as the run ends done: the done face fades and stays unread', async () => {
    const view = await runWithStep()
    press({ key: 'Tab', code: 'Tab' })
    act(() => { screen.getByTestId('desktop-agent-stop').focus() })
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      act(() => {
        view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
        view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, DONE)
      })
      act(() => { vi.advanceTimersByTime(0) })
      expect(face()).toHaveAttribute('data-ending', 'done')
      expect(document.activeElement).toBe(screen.getByTestId('desktop-agent-mark'))
      expect(trayFace()).toBe('done')
      fadesAndHides()
      expect(trayFace()).toBe('done')
    } finally {
      vi.useRealTimers()
    }
  })

  it('the person\'s own Tab onto the ended face\'s orb sees it and holds it, and a Tab away lets it go', async () => {
    const view = await runWithStep()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      act(() => {
        view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
        view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, DONE)
      })
      act(() => { vi.advanceTimersByTime(0) })
      expect(trayFace()).toBe('done')
      const orb = screen.getByTestId('desktop-agent-mark')
      press({ key: 'Tab', code: 'Tab' })
      act(() => { orb.focus() })
      expect(trayFace()).toBe('rest')
      act(() => { vi.advanceTimersByTime(8_300) })
      expect(face()).not.toHaveAttribute('data-fading', 'true')
      expect(bridge.hidePanel).not.toHaveBeenCalled()
      act(() => { orb.blur() })
      fadesAndHides()
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('desktop agent panel: the keys go with the orb that opens or closes the run', () => {
  it('the run\'s orb gives them to the opened run\'s orb', async () => {
    mount(state('running'))
    await viewIs('mark')
    keyPress(screen.getByTestId('desktop-agent-mark'))
    await viewIs('island')
    await keysOn('desktop-agent-collapse')
  })

  it('the opened run\'s orb gives them to the run\'s orb', async () => {
    mount(state('running'))
    await openIsland()
    keyPress(screen.getByTestId('desktop-agent-collapse'))
    await viewIs('mark')
    await keysOn('desktop-agent-mark')
  })

  it('the reading-aloud face\'s Steps gives them to the opened run\'s orb', async () => {
    const view = await openSession()
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'speaking'))
    keyPress(screen.getByTestId('desktop-agent-orb'))
    await viewIs('island')
    await keysOn('desktop-agent-collapse')
  })
})

describe('desktop agent panel: the keys stay on the opened run\'s head row', () => {
  it('Send what you said gives them to Stop listening', async () => {
    vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    const view = await openSession()
    runs(view)
    await openIsland()
    const take = await keepWords()
    expect(screen.getByTestId('desktop-agent-kept-row')).toContainElement(take)
    keyPress(take)
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    await keysOn('desktop-agent-stop-listening')
  })

  it('Stop gives them to the opened run\'s orb as the run ends', async () => {
    mount(state('running'))
    await openIsland()
    keyPress(within(screen.getByTestId('desktop-agent-run-row')).getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-stop')).toBeNull())
    await keysOn('desktop-agent-collapse')
  })

  it('Pause on the head row gives them to Resume in its place, and Resume brings them back', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) })) })
    await openIsland()
    const row = () => screen.getByTestId('desktop-agent-run-row')
    keyPress(within(row()).getByTestId('desktop-agent-pause'))
    await keysOn('desktop-agent-resume')
    expect(within(row()).getByTestId('desktop-agent-resume')).toBe(document.activeElement)
    keyPress(document.activeElement as HTMLElement)
    await keysOn('desktop-agent-pause')
    expect(within(row()).getByTestId('desktop-agent-pause')).toBe(document.activeElement)
  })
})

describe('desktop agent panel: the keys from the listening face', () => {
  it('on Send what you said, they stay on it as the face changes under the same words', async () => {
    vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    const view = await openSession()
    const take = await keepWords()
    act(() => { take.focus() })
    runs(view)
    await viewIs('mark')
    await keysOn('desktop-agent-take-heard')
    expect(document.activeElement).not.toBe(take)
    expect(document.activeElement).toHaveAccessibleName(take.getAttribute('aria-label')!)
  })

  it('Send what you said gives them to Stop listening on the run\'s face it starts', async () => {
    vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    await openSession()
    const take = await keepWords()
    expect(screen.getByTestId('desktop-agent-kept-row')).toContainElement(take)
    keyPress(take)
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    await viewIs('mark')
    await keysOn('desktop-agent-stop-listening')
  })
})

describe('desktop agent panel: the keys on a Send of kept words, drawn anew on the next face', () => {
  /** A face's Send of *words*, beside the voice's stop. */
  function Faces({ face, words }: { face: string; words: string }) {
    const { handlers } = useFocusCarry(() => {})
    return (
      <div {...handlers}>
        <div key={face}>
          <button type="button" aria-label={words} {...carryAs('take')} />
          <button type="button" aria-label="Stop listening" {...carryAs('switch')} />
        </div>
      </div>
    )
  }

  it.each([['the same words: that Send', 'Send “open Notes”', 'Send “open Notes”'], ['other words: the voice\'s stop, never theirs', 'Send “open Mail”', 'Stop listening']])('%s', (_case, next, to) => {
    const view = render(<Faces face="pill" words="Send “open Notes”" />)
    const send = screen.getByRole('button', { name: 'Send “open Notes”' })
    act(() => { send.focus() })
    view.rerender(<Faces face="mark" words={next} />)
    expect(send).not.toBeInTheDocument()
    expect(document.activeElement).toHaveAccessibleName(to)
  })
})

describe('desktop agent panel: the keys after a Send', () => {
  it('on the typing face, Send gives them to the run\'s orb', async () => {
    mount(state('idle'))
    await ready()
    type('press 3 in Calculator')
    keyPress(screen.getByTestId('desktop-agent-send'))
    await viewIs('mark')
    await keysOn('desktop-agent-mark')
  })

  it('on the opened run, Send steers it and gives them to the field', async () => {
    const view = mount(state('running'))
    await openIsland()
    runs(view)
    type('then press 4')
    keyPress(screen.getByTestId('desktop-agent-send'))
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    await keysOn('desktop-agent-field')
  })
})

describe('desktop agent panel: the keys a press gives to the field', () => {
  it('New gives them to the field it empties', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle'))
    })
    act(() => shortcut())
    await viewIs('island')
    act(() => shortcut())
    await viewIs('pill')
    keyPress(screen.getByTestId('desktop-agent-new'))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-new')).toBeNull())
    await keysOn('desktop-agent-field')
  })

  it('the listening face\'s orb, Type instead, gives them to the field', async () => {
    await openSession()
    keyPress(screen.getByTestId('desktop-agent-orb'))
    await keysOn('desktop-agent-field')
  })

  it('Type instead on a voice that failed gives them to the field', async () => {
    await openSession()
    act(() => {
      fx.voiceError = 'no words'
      fx.setRecording?.(false)
    })
    await screen.findByTestId('desktop-agent-voice-failed')
    keyPress(screen.getByTestId('desktop-agent-type-instead'))
    await keysOn('desktop-agent-field')
  })
})

describe('desktop agent panel: the keys on an approval', () => {
  async function approvalUp() {
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: CARD }))
    })
    await screen.findByTestId('desktop-agent-approval')
    return view
  }
  const answered = (view: ReturnType<typeof mount>) =>
    act(() => { view.store.dispatch(resolveNativeApprovalRows({ id: 'ap-1', slot: SLOT, decision: 'approved' })) })

  it.each([['Allow', 'desktop-agent-allow'], ['Deny', 'desktop-agent-deny']])('%s turns the card\'s answers off while its decision is out; the run\'s orb takes the keys once the card goes', async (_name, id) => {
    const view = await approvalUp()
    fx.handleApprovalAction.mockImplementation(() => { fx.approval = { approvalSubmitting: true } })
    keyPress(screen.getByTestId(id))
    expect(fx.handleApprovalAction).toHaveBeenCalledTimes(1)
    view.rerender(<DesktopAgentPage />)
    await waitFor(() => expect(screen.getByTestId(id)).toBeDisabled())
    // No control on the card is on to take them: they wait for the next face.
    expect(screen.getByTestId('desktop-agent-deny')).toBeDisabled()
    fx.approval = {}
    answered(view)
    await viewIs('mark')
    await keysOn('desktop-agent-mark')
  })

  /** Takes the focus off *el*, which turned off, as the browser does; the DOM
   *  in tests leaves it there. */
  const fixesUp = (el: HTMLElement) => act(() => {
    (el as HTMLButtonElement).disabled = false
    el.blur();
    (el as HTMLButtonElement).disabled = true
  })

  it('an answer that did not go through gives them back to the control that sent it, once the card\'s answers are on again', async () => {
    const view = await approvalUp()
    fx.handleApprovalAction.mockImplementation(() => { fx.approval = { approvalSubmitting: true } })
    const allow = screen.getByTestId('desktop-agent-allow')
    keyPress(allow)
    view.rerender(<DesktopAgentPage />)
    await waitFor(() => expect(allow).toBeDisabled())
    fixesUp(allow)
    expect(document.activeElement).toBe(document.body)
    fx.approval = { approvalNoticeKind: 'error', approvalNotice: 'Could not submit that decision.' }
    view.rerender(<DesktopAgentPage />)
    await keysOn('desktop-agent-allow')
    // The key that sent it, still down, sends nothing more.
    expect(fireEvent.keyDown(allow, { key: 'Enter', code: 'Enter', repeat: true })).toBe(false)
  })

  it('a press elsewhere while the answer is out lets them go for good', async () => {
    const view = await approvalUp()
    fx.handleApprovalAction.mockImplementation(() => { fx.approval = { approvalSubmitting: true } })
    const allow = screen.getByTestId('desktop-agent-allow')
    keyPress(allow)
    view.rerender(<DesktopAgentPage />)
    await waitFor(() => expect(allow).toBeDisabled())
    fixesUp(allow)
    fireEvent.pointerDown(screen.getByTestId('desktop-agent-approval-request'))
    fx.approval = {}
    view.rerender(<DesktopAgentPage />)
    await waitFor(() => expect(allow).not.toBeDisabled())
    expect(document.activeElement).toBe(document.body)
  })

  it('a card that comes takes none; once it goes, the run\'s orb takes back the keys its face had', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    press({ key: 'Tab', code: 'Tab' })
    act(() => { screen.getByTestId('desktop-agent-mark').focus() })
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: CARD }))
    })
    const card = await screen.findByTestId('desktop-agent-approval')
    expect(card.contains(document.activeElement)).toBe(false)
    answered(view)
    await viewIs('mark')
    await keysOn('desktop-agent-mark')
  })

  it('a scope picked under the override card\'s buttons gives them to the run\'s orb once the card goes', async () => {
    fx.approval = { approvalLabel: 'Running: rm -rf /', approvalDenyRule: 'rm -rf /.*', approvalDenyFamily: 'wipe', approvalDenyCommand: 'rm -rf /' }
    const view = await approvalUp()
    keyPress(screen.getByTestId('deny-override-trigger'))
    keyPress(screen.getByTestId('deny-override-once'))
    expect(fx.handleApprovalAction).toHaveBeenCalledTimes(1)
    answered(view)
    await viewIs('mark')
    await keysOn('desktop-agent-mark')
  })

  it('the card\'s Stop gives them to the run\'s orb as the run ends', async () => {
    await approvalUp()
    keyPress(within(screen.getByTestId('desktop-agent-approval')).getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-approval')).toBeNull())
    await keysOn('desktop-agent-mark')
  })

  it('the dismissed error gives them to Deny, the card\'s answer that commits nothing', async () => {
    fx.approval = { approvalNoticeKind: 'error', approvalNotice: 'Could not submit that decision.' }
    const view = await approvalUp()
    fx.setApprovalNotice.mockImplementation(() => { fx.approval = {} })
    const dismiss = within(screen.getByTestId('desktop-agent-approval-error')).getByRole('button')
    keyPress(dismiss)
    view.rerender(<DesktopAgentPage />)
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-approval-error')).toBeNull())
    await keysOn('desktop-agent-deny')
  })
})

describe('desktop agent panel: the keys on a question', () => {
  async function questionUp(questions = QUESTIONS) {
    vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions })) })
    return await screen.findByTestId('compact-question-card')
  }

  it('Submit gives them to the run\'s orb once the card goes', async () => {
    const card = await questionUp()
    fireEvent.click(within(card).getByText('Groceries'))
    keyPress(within(card).getByTestId('compact-question-submit'))
    await waitFor(() => expect(api.answerQuestion).toHaveBeenCalledTimes(1))
    await viewIs('mark')
    await keysOn('desktop-agent-mark')
  })

  it('Dismiss gives them to the run\'s orb once the card goes', async () => {
    const card = await questionUp()
    keyPress(within(card).getByTestId('compact-question-dismiss'))
    await waitFor(() => expect(screen.queryByTestId('compact-question-card')).toBeNull())
    await viewIs('mark')
    await keysOn('desktop-agent-mark')
  })

  it('a pick that moves to the next question gives them to the choices, which commit nothing', async () => {
    const card = await questionUp(TWO_QUESTIONS)
    keyPress(within(card).getByText('Groceries').closest('button')!)
    await screen.findByText('Which list?')
    await keysOn('compact-question-choices')
  })

  it('Next, onto a last question with no answer yet, gives them to Previous question', async () => {
    const card = await questionUp([{ ...QUESTIONS[0], multiSelect: true }, TWO_QUESTIONS[1]])
    fireEvent.click(within(card).getByText('Groceries'))
    keyPress(within(card).getByTestId('compact-question-next'))
    await within(card).findByText('Which list?')
    expect(within(card).getByTestId('compact-question-submit')).toBeDisabled()
    await waitFor(() => expect(document.activeElement).toBe(within(card).getByRole('button', { name: i18nT('components.questionCard.previous_question') })))
  })

  it('an arrow that turns off on the page it opens gives them to the other arrow', async () => {
    const card = await questionUp(TWO_QUESTIONS)
    const arrow = (key: string) => within(card).getByRole('button', { name: i18nT(`components.questionCard.${key}`) })
    keyPress(arrow('next_question'))
    await within(card).findByText('Which list?')
    await waitFor(() => expect(document.activeElement).toBe(arrow('previous_question')))
    keyPress(arrow('previous_question'))
    await within(card).findByText('Which note?')
    await waitFor(() => expect(document.activeElement).toBe(arrow('next_question')))
  })
})

describe('desktop agent panel: the keys on the grants card', () => {
  it('Allow, off while its ask is out, gives them to the field, where they stay once the grant is on', async () => {
    let readings = { accessibility: 'missing', screen_recording: 'granted' }
    let answer: (a: string) => void = () => {}
    window.computerUseGrantAPI = {
      ask: vi.fn(() => new Promise<string>(resolve => { answer = resolve })),
      state: vi.fn(async () => readings),
    } as never
    mount(state('idle'))
    await ready()
    const allow = await screen.findByTestId('permissions-allow-accessibility')
    keyPress(allow)
    // The browser takes the keys off a control that turns off.
    await waitFor(() => expect(allow).toBeDisabled())
    await keysOn('desktop-agent-field')
    readings = { accessibility: 'granted', screen_recording: 'granted' }
    await act(async () => { answer('asked') })
    await waitFor(() => expect(screen.queryByTestId('permissions-card')).toBeNull())
    await keysOn('desktop-agent-field')
  })

  it('Open System Settings, after an ask the app could not make, gives them to the field once the grant is on and the card goes', async () => {
    let readings = { accessibility: 'missing', screen_recording: 'granted' }
    window.computerUseGrantAPI = { ask: vi.fn(async () => 'unsupported'), state: vi.fn(async () => readings) } as never
    vi.spyOn(window, 'open').mockReturnValue(null)
    mount(state('idle'))
    await ready()
    fireEvent.click(await screen.findByTestId('permissions-allow-accessibility'))
    const open = await screen.findByTestId('permissions-open-accessibility')
    // Granted in the pane: the read that Open's press makes sees it.
    readings = { accessibility: 'granted', screen_recording: 'granted' }
    keyPress(open)
    await waitFor(() => expect(screen.queryByTestId('permissions-card')).toBeNull())
    await keysOn('desktop-agent-field')
  })

  it('Restart, off while the app restarts, gives them to the field, where they stay when the restart is refused', async () => {
    window.computerUseGrantAPI = { ask: vi.fn(async () => 'asked'), state: vi.fn(async () => ({ accessibility: 'granted', screen_recording: 'restart' })) } as never
    let refuse: (r: { ok: boolean }) => void = () => {}
    window.updateAPI = { relaunch: vi.fn(() => new Promise(resolve => { refuse = resolve })) } as never
    mount(state('idle'))
    await ready()
    const restart = await screen.findByTestId('permissions-restart-screen_recording')
    keyPress(restart)
    await waitFor(() => expect(restart).toBeDisabled())
    await keysOn('desktop-agent-field')
    await act(async () => { refuse({ ok: false }) })
    await screen.findByTestId('permissions-restart-error-screen_recording')
    expect(restart).not.toBeDisabled()
    await keysOn('desktop-agent-field')
  })

  it('Retry gives them to the field once the read works', async () => {
    let fails = true
    window.computerUseGrantAPI = {
      ask: vi.fn(async () => 'asked'),
      state: vi.fn(async () => { if (fails) throw new Error('no read'); return { accessibility: 'missing', screen_recording: 'granted' } }),
    } as never
    mount(state('idle'))
    await ready()
    const retry = await screen.findByTestId('permissions-retry')
    fails = false
    keyPress(retry)
    await screen.findByTestId('permissions-allow-accessibility')
    await keysOn('desktop-agent-field')
  })
})
