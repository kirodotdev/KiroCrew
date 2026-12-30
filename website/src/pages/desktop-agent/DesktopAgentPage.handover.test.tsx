/**
 * What the desktop agent panel keeps through a change of face
 * (`DesktopAgentPage.tsx`). One request field stands through the typing, the
 * listening and the failed faces, so the keys, the caret and a word being
 * composed stay in it; once a run's face takes it off, the orb holds its keys
 * and gives them back to the next field. A summons that asks for the field
 * shows it after a failed voice too. A key held through a move of the keys
 * presses nothing on the control that took them. In a session the run's face
 * has two buttons and opens with the Down Arrow. Under a card and beside an
 * ending the voice keeps its stop and its kept words, and a second request
 * shows its own words, never a step of the run before. The level bars follow one
 * plain capture as they follow a session, and nothing in a face scrolls the
 * surface. What only a browser lays out or scrolls is the harness's
 * (`scripts/lib/desktop-agent-voice-scenes.mjs`).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { bridge, commandD, endDesktopAgentPageCase, enter, field, fx, mount, openIsland, panel, press, ready, resetDesktopAgentPageCase, shortcut, SLOT, state, summon, tool, type, viewIs } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { appendSlotMessage, setQuestionCard, setVoicePlaying, startServerTurn } from '../../store/chatSlice'
import { i18nT } from '../../i18n/t'
import { AWAY_ATTR } from '../../components/pressArm'
import { INPUT_MODE_STORAGE_KEY } from './useDesktopAgentPanel'

beforeEach(() => {
  resetDesktopAgentPageCase()
})

afterEach(() => {
  fx.sendTurn.mockReset()
  endDesktopAgentPageCase()
})

const listens = () => waitFor(() => expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening'))
const focused = () => (document.activeElement as HTMLElement | null)?.dataset.testid

async function openSession() {
  const view = mount(state('idle'))
  await ready()
  await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
  act(() => shortcut())
  await listens()
  return view
}

function runs(view: ReturnType<typeof mount>) {
  act(() => {
    view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running'))
    view.store.dispatch(startServerTurn({ slot: SLOT, epoch: 0 }))
  })
}

/** Words the session heard and kept, not meant for the agent. */
async function keepWords() {
  act(() => {
    fx.host?.setInput('did you see the game')
    fx.host?.onAutoSubmit()
  })
  return await screen.findByTestId('desktop-agent-take-heard')
}

function voiceFails() {
  act(() => {
    fx.voiceError = i18nT('lib.sttProviders.stream_error_decode_failed')
    fx.setRecording?.(false)
  })
}

describe('desktop agent panel: one field through the typing, listening and failed faces', () => {
  it('Command+D from the field, words heard, then Enter: the field has the keys and sends them', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    mount(state('idle'))
    await ready()
    const el = field()
    act(() => { el.focus() })
    commandD()
    await listens()
    expect(field()).toBe(el)
    expect(document.activeElement).toBe(el)
    act(() => { fx.host?.setInput('open Notes') })
    fireEvent.keyDown(document.activeElement!, { key: 'Enter', code: 'Enter' })
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(fx.sendTurn.mock.calls[0][0]).toMatchObject({ message: 'open Notes' })
  })

  it('it is the same element, with the keys, as listening ends, a reply is read, words are kept and the voice fails', async () => {
    vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    const view = await openSession()
    const el = field()
    act(() => { el.focus() })
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    expect(field()).toBe(el)
    act(() => { view.store.dispatch(setVoicePlaying(false)) })
    await keepWords()
    expect(field()).toBe(el)
    expect(document.activeElement).toBe(el)
    voiceFails()
    await screen.findByTestId('desktop-agent-voice-failed')
    expect(field()).toBe(el)
    expect(document.activeElement).toBe(el)
    // What is typed there is the request, on the face that shows it.
    type('open Notes')
    expect(screen.getByTestId('desktop-agent-field-row')).toContainElement(el)
    expect(document.activeElement).toBe(el)
    expect(el).not.toHaveClass('sr-only')
  })

  it('words heard past the field\'s width keep the newest in view', async () => {
    await openSession()
    const el = field()
    Object.defineProperty(el, 'scrollWidth', { configurable: true, value: 531 })
    act(() => { fx.host?.setInput('add oat milk, two loaves of rye bread and a bag of oranges') })
    expect(el.scrollLeft).toBe(531)
    expect(el.style.maskImage).toContain('linear-gradient')
    // Off the listening face, no fade stays on the words.
    fireEvent.click(screen.getByTestId('desktop-agent-stop-listening'))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-voice-row')).toBeNull())
    expect(field()).toBe(el)
    expect(el.style.maskImage).toBe('')
  })

  it.each([
    ['takes them back', ''],
    ['takes them back, the window away and back with the keys meanwhile', 'window'],
    ['leaves them with the orb when the person pressed a key there since', 'key'],
  ])('a run\'s face holds the field\'s keys, and the listening face after it %s', async (_case, since) => {
    const view = await openSession()
    act(() => { field().focus() })
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await viewIs('mark')
    await waitFor(() => expect(focused()).toBe('desktop-agent-mark-face'))
    const holder = document.activeElement!
    if (since === 'key') fireEvent.keyDown(holder, { key: 'Shift', code: 'ShiftLeft' })
    if (since === 'window') {
      act(() => { fireEvent.blur(holder); fireEvent.blur(window) })
      act(() => { fireEvent.focus(window); fireEvent.focus(holder) })
    }
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle')) })
    await viewIs('pill')
    await waitFor(() => expect(focused()).toBe(since === 'key' ? 'desktop-agent-orb' : 'desktop-agent-field'))
  })
})

describe('desktop agent panel: a summons after a failed voice', () => {
  it('the Ask app\'s click shows the field with the keys, the reason still under it, until the next listen', async () => {
    await openSession()
    voiceFails()
    await screen.findByTestId('desktop-agent-voice-failed')
    act(() => summon())
    expect(screen.queryByTestId('desktop-agent-voice-failed')).toBeNull()
    expect(screen.getByTestId('desktop-agent-field-row')).toContainElement(field())
    expect(field()).not.toHaveClass('sr-only')
    expect(document.activeElement).toBe(field())
    expect(screen.getByTestId('desktop-agent-voice-error')).toBeInTheDocument()
    expect(fx.startVoice).toHaveBeenCalledTimes(1)
    act(() => shortcut())
    await listens()
    voiceFails()
    expect(await screen.findByTestId('desktop-agent-voice-failed')).toBeInTheDocument()
  })
})

describe('desktop agent panel: a key that moved the keys', () => {
  it('held down, its repeats press nothing on the control that took them; the next press does', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: [{ question: 'Which note?', options: [{ label: 'Groceries' }] }] })) })
    const card = await screen.findByTestId('compact-question-card')
    vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    fireEvent.click(within(card).getByText('Groceries'))
    const submit = within(card).getByTestId('compact-question-submit')
    press({ key: 'Tab', code: 'Tab' })
    act(() => { submit.focus() })
    fireEvent.keyDown(submit, { key: 'Enter', code: 'Enter' })
    fireEvent.click(submit)
    await viewIs('mark')
    await waitFor(() => expect(focused()).toBe('desktop-agent-mark'))
    const orb = document.activeElement!
    expect(fireEvent.keyDown(orb, { key: 'Enter', code: 'Enter', repeat: true })).toBe(false)
    expect(fireEvent.keyDown(orb, { key: 'Enter', code: 'Enter' })).toBe(true)
  })
})

describe('desktop agent panel: the run\'s face in a session', () => {
  it('has Stop and Stop listening, and the Down Arrow opens the run, whose orb closes it', async () => {
    const view = await openSession()
    runs(view)
    await viewIs('mark')
    const face = screen.getByTestId('desktop-agent-mark-face')
    expect(within(face).getAllByRole('button').map(b => b.dataset.testid)).toEqual(['desktop-agent-stop', 'desktop-agent-stop-listening'])
    expect(face).toHaveAttribute('aria-keyshortcuts', 'ArrowDown')
    expect(screen.getByTestId('desktop-agent-stop')).toHaveAttribute('aria-keyshortcuts', 'ArrowDown')
    press({ key: 'ArrowDown', code: 'ArrowDown', shiftKey: true })
    press({ key: 'ArrowDown', code: 'ArrowDown', repeat: true })
    expect(panel()).toHaveAttribute('data-view', 'mark')
    press({ key: 'ArrowDown', code: 'ArrowDown' })
    await viewIs('island')
    fireEvent.click(screen.getByTestId('desktop-agent-collapse'))
    await viewIs('mark')
  })

  it('paused, Stop listening is on it still, and Stop listening\'s keys never go to Resume', async () => {
    const view = await openSession()
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('paused')) })
    await viewIs('mark')
    const face = screen.getByTestId('desktop-agent-mark-face')
    const stop = within(face).getByTestId('desktop-agent-stop-listening')
    expect(stop).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_listening'))
    expect(within(face).getByTestId('desktop-agent-resume')).toHaveAccessibleName(i18nT('desktopAgent.panel.resume'))
    press({ key: 'Tab', code: 'Tab' })
    act(() => { stop.focus() })
    fireEvent.click(stop)
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: true, listening: false })))
    await waitFor(() => expect(focused()).toBe('desktop-agent-mark'))
    expect(api.resumeDesktopAgent).not.toHaveBeenCalled()
  })

  it('no row of a listening face holds more than three buttons, the one that hides the panel last in its row: kept words have a row of their own', async () => {
    vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    const view = await openSession()
    const buttons = () => screen.getAllByRole('button').map(b => b.dataset.testid)
    expect(buttons()).toEqual(['desktop-agent-stop-listening', 'desktop-agent-hide', 'desktop-agent-orb'])
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    expect(buttons()).toEqual(['desktop-agent-stop-listening', 'desktop-agent-hide', 'desktop-agent-orb'])
    act(() => { view.store.dispatch(setVoicePlaying(false)) })
    await keepWords()
    expect(buttons()).toEqual(['desktop-agent-stop-listening', 'desktop-agent-hide', 'desktop-agent-take-heard', 'desktop-agent-orb'])
    voiceFails()
    await screen.findByTestId('desktop-agent-voice-failed')
    expect(buttons()).toEqual(['desktop-agent-voice-retry', 'desktop-agent-type-instead', 'desktop-agent-hide'])
  })
})

describe('desktop agent panel: the voice under a card and beside an ending', () => {
  const CARD = { role: 'permission', content: 'Click in Notes', cls: 'msg msg-p', meta: { approval_id: 'ap-1', tool_call_id: 'call-1' } }
  const cards: [string, string, (view: ReturnType<typeof mount>) => void][] = [
    ['an approval', 'desktop-agent-approval', view => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: CARD })) }],
    ['a question', 'compact-question-card', view => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: [{ question: 'Which note?', options: [{ label: 'Groceries' }] }] })) }],
  ]

  it.each(cards)('under %s, Stop listening ends the session, a reply read has Stop reading, and the card stays', async (_name, card, show) => {
    const view = await openSession()
    runs(view)
    await viewIs('mark')
    act(() => { show(view) })
    await screen.findByTestId(card)
    const stop = () => within(screen.getByTestId('desktop-agent-island')).getByTestId('desktop-agent-stop-listening')
    expect(stop()).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_listening'))
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    expect(stop()).not.toHaveAccessibleName(i18nT('desktopAgent.panel.stop_listening'))
    act(() => { view.store.dispatch(setVoicePlaying(false)) })
    fireEvent.click(stop())
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: true, listening: false })))
    expect(screen.getByTestId(card)).toBeInTheDocument()
    expect(screen.queryByTestId('desktop-agent-voice-bar')).toBeNull()
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
  })

  it('a button of the voice or of the run that changes what it does is another button, which takes the keys', async () => {
    const view = await openSession()
    runs(view)
    await viewIs('mark')
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: [{ question: 'Which note?', options: [{ label: 'Groceries' }] }] })) })
    await screen.findByTestId('compact-question-card')
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    // A browser presses only the button a press or a held Space began on.
    const reading = screen.getByTestId('desktop-agent-stop-listening')
    act(() => { reading.focus() })
    act(() => { view.store.dispatch(setVoicePlaying(false)) })
    const listening = screen.getByTestId('desktop-agent-stop-listening')
    expect(listening).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_listening'))
    expect(reading).not.toBeInTheDocument()
    expect(document.activeElement).toBe(listening)
  })

  it('Pause that turns into Resume is another button, which takes the keys', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    await openIsland()
    const pause = screen.getByTestId('desktop-agent-pause')
    act(() => { pause.focus() })
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('paused')) })
    const resume = await screen.findByTestId('desktop-agent-resume')
    expect(pause).not.toBeInTheDocument()
    expect(document.activeElement).toBe(resume)
  })

  it('a run that failed, opened while the session listens, shows its glyph and Not done, and the status line Listening', async () => {
    const view = await openSession()
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await viewIs('mark')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'tool', content: 'Refused: computer_click', cls: 'msg msg-t', meta: { tool_call_id: 'call-1' } } as never }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } })
    })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-mark-face')).toHaveAttribute('data-ending', 'not-done'))
    fireEvent.click(screen.getByTestId('desktop-agent-mark'))
    await viewIs('island')
    expect(screen.getByTestId('desktop-agent-slot')).toHaveAttribute('data-desktop-agent-slot', 'notdone')
    expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-ring', 'notdone')
    const now = screen.getByTestId('desktop-agent-now')
    expect(now).toHaveTextContent(i18nT('desktopAgent.panel.step_not_done'))
    expect(now).not.toHaveAttribute('aria-hidden')
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(i18nT('desktopAgent.panel.status_listening'))
    expect(screen.getByTestId('desktop-agent-stop-listening')).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_listening'))
  })

  it.each(cards)('under %s, kept words show Not sent and Send, whose press sends them', async (_name, card, show) => {
    vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    const view = await openSession()
    runs(view)
    await viewIs('mark')
    act(() => { show(view) })
    await screen.findByTestId(card)
    const take = await keepWords()
    expect(screen.getByTestId('desktop-agent-island')).toContainElement(take)
    expect(screen.getByTestId('desktop-agent-take-heard-held')).toHaveTextContent(i18nT('desktopAgent.panel.not_sent'))
    fireEvent.click(take)
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledWith(expect.objectContaining({ message: 'did you see the game' })))
  })

  it('beside how a run ended, kept words show Not sent and Send', async () => {
    vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    const view = await openSession()
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await viewIs('mark')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) })) })
    await keepWords()
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } }) })
    const face = await waitFor(() => {
      const el = screen.getByTestId('desktop-agent-mark-face')
      expect(el).toHaveAttribute('data-ending', 'done')
      return el
    })
    expect(within(face).getByTestId('desktop-agent-take-heard')).toBeInTheDocument()
    expect(within(face).getByTestId('desktop-agent-take-heard-held')).toHaveTextContent(i18nT('desktopAgent.panel.not_sent'))
  })
})

describe('desktop agent panel: kept words another sentence replaces', () => {
  it('have a Send of their own, so a press begun on one never sends the next', async () => {
    vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    await openSession()
    const first = await keepWords()
    act(() => {
      fx.host?.setInput('and the other one')
      fx.host?.onAutoSubmit()
    })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-take-heard')).toHaveTextContent('and the other one'))
    expect(first.isConnected).toBe(false)
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })
})

describe('desktop agent panel: kept words through a change of face', () => {
  it('go on counting down to the moment they go, on the run\'s face, opened, and under a card', async () => {
    vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
    const view = await openSession()
    vi.useFakeTimers({ toFake: ['Date'] })
    const at = new Date('2026-01-01T12:00:00Z').getTime()
    vi.setSystemTime(new Date('2026-01-01T12:00:00Z'))
    try {
      await keepWords()
      const left = () => screen.getByTestId('desktop-agent-take-heard-left').textContent
      expect(left()).toBe(i18nT('desktopAgent.panel.kept_goes', { time: '8s' }))
      vi.setSystemTime(at + 2_100)
      runs(view)
      await viewIs('mark')
      expect(left()).toBe(i18nT('desktopAgent.panel.kept_goes', { time: '6s' }))
      vi.setSystemTime(at + 3_600)
      press({ key: 'ArrowDown', code: 'ArrowDown' })
      await viewIs('island')
      expect(left()).toBe(i18nT('desktopAgent.panel.kept_goes', { time: '5s' }))
      vi.setSystemTime(at + 5_200)
      act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-9', questions: [{ question: 'Which note?', options: [{ label: 'Groceries' }] }] })) })
      await screen.findByTestId('compact-question-card')
      expect(left()).toBe(i18nT('desktopAgent.panel.kept_goes', { time: '3s' }))
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('desktop agent panel: a draft in a field that other words stand over', () => {
  async function draftThenSession() {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    const view = mount(state('idle'))
    await ready()
    type('open my mail and')
    act(() => shortcut())
    await listens()
    return view
  }
  /** The field's words, on screen or not. */
  const draft = () => fx.host?.inputRef.current
  const sent = () => (fx.sendTurn.mock.calls[0][0] as { message: string }).message

  it('Enter sends nothing the person cannot see; once the field is back, it sends the draft', async () => {
    const view = await draftThenSession()
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    expect(field()).toHaveClass('sr-only')
    enter()
    await act(async () => {})
    expect(fx.sendTurn).not.toHaveBeenCalled()
    expect(field()).toHaveValue('open my mail and')
    act(() => { view.store.dispatch(setVoicePlaying(false)) })
    expect(field()).not.toHaveClass('sr-only')
    enter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sent()).toBe('open my mail and')
  })

  /** What the capture heard, then its end, which the shortcut's press sends. */
  const hears = (words: string) => act(() => {
    fx.host?.setInput(`open my mail and ${words}`)
    fx.host?.onAutoSubmit()
  })

  it('the shortcut sends the draft with the words heard while the person sees both', async () => {
    await draftThenSession()
    act(() => shortcut())
    expect(fx.stopVoice).toHaveBeenLastCalledWith('send')
    hears('read the first one')
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sent()).toBe('open my mail and read the first one')
    expect(draft()).toBe('')
  })

  it.each([
    ['a reply is read over it', (view: ReturnType<typeof mount>) => { view.store.dispatch(setVoicePlaying(true)) }],
    ['a card covers it, with no run live', (view: ReturnType<typeof mount>) => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-9', questions: [{ question: 'Which note?', options: [{ label: 'Groceries' }] }] })) }],
  ])('the shortcut while %s sends the words heard alone, and the draft stays', async (_case, covers) => {
    const view = await draftThenSession()
    act(() => covers(view))
    act(() => shortcut())
    expect(fx.stopVoice).toHaveBeenLastCalledWith('send')
    hears('read the first one')
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sent()).toBe('read the first one')
    expect(draft()).toBe('open my mail and')
  })

  it('the shortcut over a hidden draft that changed since the words were heard brings the field into view, with both, and sends nothing', async () => {
    const view = await draftThenSession()
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    expect(field()).toHaveClass('sr-only')
    act(() => { fx.host?.setInput('open my mail and read the first one') })
    act(() => shortcut())
    // Words a send gave back joined the field meanwhile.
    type('open my mail and read the first one open Notes')
    act(() => { view.store.dispatch(setVoicePlaying(false)); fx.host?.onAutoSubmit() })
    await waitFor(() => expect(document.activeElement).toBe(field()))
    expect(field()).not.toHaveClass('sr-only')
    expect(field()).toHaveValue('open my mail and read the first one open Notes')
    expect(fx.sendTurn).not.toHaveBeenCalled()
    enter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sent()).toBe('open my mail and read the first one open Notes')
  })

  it('a field on a face that waits out of view for the window\'s room counts as hidden: Enter sends nothing, and the shortcut the words heard alone', async () => {
    await draftThenSession()
    const waiting = field().closest('[data-desktop-agent-face]') as HTMLElement
    waiting.setAttribute(AWAY_ATTR, '')
    enter()
    expect(fx.sendTurn).not.toHaveBeenCalled()
    act(() => shortcut())
    waiting.removeAttribute(AWAY_ATTR)
    hears('read the first one')
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sent()).toBe('read the first one')
    expect(draft()).toBe('open my mail and')
  })

  it('the shortcut over a hidden draft with nothing heard sends nothing', async () => {
    const view = await draftThenSession()
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    expect(field()).toHaveClass('sr-only')
    act(() => shortcut())
    expect(fx.stopVoice).toHaveBeenLastCalledWith('send')
    act(() => { fx.host?.onAutoSubmit() })
    await act(async () => {})
    expect(fx.sendTurn).not.toHaveBeenCalled()
    expect(field()).toHaveValue('open my mail and')
  })
})

describe('desktop agent panel: a reply read aloud with no session', () => {
  const stop = () => screen.getByTestId('desktop-agent-stop-listening')
  const reads = (view: ReturnType<typeof mount>) => act(() => { view.store.dispatch(setVoicePlaying(true)) })

  it('has its stop in the switch\'s place, on a typing face that stays open while it is read', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    const view = mount(state('idle'))
    await ready()
    act(() => { field().focus() })
    reads(view)
    expect(stop()).toHaveTextContent(i18nT('desktopAgent.panel.stop_voice'))
    expect(screen.queryByTestId('desktop-agent-mode')).toBeNull()
    act(() => { fireEvent.blur(field(), { relatedTarget: null }) })
    expect(panel()).toHaveAttribute('data-view', 'pill')
    expect(stop()).toBeInTheDocument()
  })

  it('keeps its stop after the voice failed, whose reason stays under the field', async () => {
    const view = await openSession()
    voiceFails()
    await screen.findByTestId('desktop-agent-voice-failed')
    reads(view)
    expect(stop()).toHaveTextContent(i18nT('desktopAgent.panel.stop_voice'))
    expect(screen.queryByTestId('desktop-agent-voice-failed')).toBeNull()
    expect(screen.getByTestId('desktop-agent-voice-error')).toBeInTheDocument()
  })
})

describe('desktop agent panel: a second request in the same chat', () => {
  it('shows its own words on their way, and neither shows nor says a step of the run before', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    const view = mount(state('idle'))
    await ready()
    // Its last step never returned, as when a Stop cut it.
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') })) })
    vi.spyOn(api, 'askDesktopAgent').mockImplementation(() => new Promise(() => {}))
    type('now read it back')
    enter()
    await viewIs('mark')
    expect(screen.getByTestId('desktop-agent-chip-word')).toHaveTextContent('now read it back')
    expect(screen.queryByTestId('desktop-agent-caption')).toBeNull()
    press({ key: 'ArrowDown', code: 'ArrowDown' })
    await viewIs('island')
    expect(screen.getByTestId('desktop-agent-step-said')).toBeEmptyDOMElement()
    expect(screen.queryByTestId('desktop-agent-step')).toBeNull()
  })
})

describe('desktop agent panel: the surface', () => {
  it('and the page around it clip and never scroll', async () => {
    mount(state('idle'))
    await ready()
    for (const id of ['desktop-agent-surface', 'desktop-agent-panel']) {
      expect(screen.getByTestId(id)).toHaveClass('overflow-clip')
      expect(screen.getByTestId(id).className).not.toMatch(/overflow-(hidden|auto|scroll)/)
    }
  })
})
