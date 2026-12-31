/**
 * What the desktop agent panel keeps through a change of face
 * (`DesktopAgentPage.tsx`). One request field stands through the typing, the
 * listening and the failed faces, so the keys, the caret and a word being
 * composed stay in it, and a run's card has a field for its keys. A summons that asks for the field
 * shows it after a failed voice too. A key held through a move of the keys
 * presses nothing on the control that took them. Under a card and beside an
 * ending the voice keeps its stop, and a second request
 * shows its own words, never a step of the run before. The level bars follow one
 * plain capture as they follow a session, and nothing in a face scrolls the
 * surface. What only a browser lays out or scrolls is the harness's
 * (`scripts/lib/desktop-agent-voice-scenes.mjs`).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { bridge, commandD, endDesktopAgentPageCase, enter, field, fx, mount, panel, panelHidden, panelShown, press, ready, resetDesktopAgentPageCase, shellStop, shortcut, SLOT, state, summon, tool, type, viewIs } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { appendSlotMessage, clearQuestionCard, setQuestionCard, setVoicePlaying, startServerTurn } from '../../store/chatSlice'
import { i18nT } from '../../i18n/t'
import { AWAY_ATTR } from '../../components/pressArm'
import { afterPaint } from '../../lib/pageDrawn'
import { INPUT_MODE_STORAGE_KEY, UNSENT_WORDS_STORAGE_KEY } from './useDesktopAgentPanel'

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

  it('it is the same element, with the keys, as listening ends, a reply is read, and the voice fails', async () => {
    const view = await openSession()
    const el = field()
    act(() => { el.focus() })
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    expect(field()).toBe(el)
    act(() => { view.store.dispatch(setVoicePlaying(false)) })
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

  it('a run\'s card has a field for its keys, and the listening face after it takes them back', async () => {
    const view = await openSession()
    act(() => { field().focus() })
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await viewIs('island')
    await waitFor(() => expect(document.activeElement).toBe(field()))
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle')) })
    await viewIs('pill')
    await waitFor(() => expect(document.activeElement).toBe(field()))
  })
})

describe('desktop agent panel: a card that comes over the field', () => {
  it('leaves its keys with the icon, and the field has them again once it went, unless the person pressed something', async () => {
    const ask = { slot: SLOT, ask_id: 'ask-1', questions: [{ question: 'Which note?', options: [{ label: 'Groceries' }] }] }
    const view = mount(state('running'))
    await viewIs('island')
    for (const pressed of [false, true]) {
      act(() => { field().focus() })
      act(() => { view.store.dispatch(setQuestionCard(ask)) })
      await screen.findByTestId('compact-question-card')
      await waitFor(() => expect(focused()).toBe('desktop-agent-orb'))
      if (pressed) press({ key: 'Shift', code: 'ShiftLeft' })
      if (pressed) fireEvent.keyDown(document.activeElement!, { key: 'Shift', code: 'ShiftLeft' })
      act(() => { view.store.dispatch(clearQuestionCard({ slot: SLOT })) })
      await waitFor(() => expect(screen.queryByTestId('compact-question-card')).toBeNull())
      await waitFor(() => expect(focused()).toBe(pressed ? 'desktop-agent-orb' : 'desktop-agent-field'))
    }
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
    await viewIs('island')
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: [{ question: 'Which note?', options: [{ label: 'Groceries' }] }] })) })
    const card = await screen.findByTestId('compact-question-card')
    vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    fireEvent.click(within(card).getByText('Groceries'))
    const submit = within(card).getByTestId('compact-question-submit')
    press({ key: 'Tab', code: 'Tab' })
    act(() => { submit.focus() })
    fireEvent.keyDown(submit, { key: 'Enter', code: 'Enter' })
    fireEvent.click(submit)
    await viewIs('island')
    await waitFor(() => expect(focused()).toBe('desktop-agent-orb'))
    const orb = document.activeElement!
    expect(fireEvent.keyDown(orb, { key: 'Enter', code: 'Enter', repeat: true })).toBe(false)
    expect(fireEvent.keyDown(orb, { key: 'Enter', code: 'Enter' })).toBe(true)
  })
})

describe('desktop agent panel: the run\'s card in a session', () => {
  it('has Stop and the voice\'s stop, and paused also Resume, which never takes the keys of the voice\'s stop', async () => {
    const view = await openSession()
    runs(view)
    await viewIs('island')
    const buttons = () => within(screen.getByTestId('desktop-agent-island')).getAllByRole('button').map(b => b.dataset.testid)
    expect(buttons()).toEqual(['desktop-agent-stop', 'desktop-agent-pause', 'desktop-agent-hide', 'desktop-agent-stop-listening'])
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('paused')) })
    await screen.findByTestId('desktop-agent-resume')
    const stop = screen.getByTestId('desktop-agent-stop-listening')
    press({ key: 'Tab', code: 'Tab' })
    act(() => { stop.focus() })
    fireEvent.click(stop)
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: true, listening: false })))
    // The switch stands in its place.
    await waitFor(() => expect(focused()).toBe('desktop-agent-mode'))
    expect(api.resumeDesktopAgent).not.toHaveBeenCalled()
  })

  it('a listening face\'s row ends with the button that hides the panel: no other control comes after it', async () => {
    const view = await openSession()
    const buttons = () => screen.getAllByRole('button').map(b => b.dataset.testid)
    expect(buttons()).toEqual(['desktop-agent-orb', 'desktop-agent-stop-listening', 'desktop-agent-mode', 'desktop-agent-hide'])
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    expect(buttons()).toEqual(['desktop-agent-orb', 'desktop-agent-stop-listening', 'desktop-agent-hide'])
    act(() => { view.store.dispatch(setVoicePlaying(false)) })
    voiceFails()
    await screen.findByTestId('desktop-agent-voice-failed')
    expect(buttons()).toEqual(['desktop-agent-orb', 'desktop-agent-voice-retry', 'desktop-agent-type-instead', 'desktop-agent-hide'])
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
    await viewIs('island')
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
    await viewIs('island')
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
    await viewIs('island')
    const pause = screen.getByTestId('desktop-agent-pause')
    act(() => { pause.focus() })
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('paused')) })
    const resume = await screen.findByTestId('desktop-agent-resume')
    expect(pause).not.toBeInTheDocument()
    expect(document.activeElement).toBe(resume)
  })

  it('a run that failed while the session listens shows its glyph and Not done, and the status line Listening', async () => {
    const view = await openSession()
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await viewIs('island')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'tool', content: 'Refused: computer_click', cls: 'msg msg-t', meta: { tool_call_id: 'call-1' } } as never }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } })
    })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-slot')).toHaveAttribute('data-desktop-agent-slot', 'notdone'))
    expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-ring', 'notdone')
    const now = screen.getByTestId('desktop-agent-now')
    expect(now).toHaveTextContent(i18nT('desktopAgent.panel.step_not_done'))
    expect(now).not.toHaveAttribute('aria-hidden')
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(i18nT('desktopAgent.panel.status_listening'))
    expect(screen.getByTestId('desktop-agent-stop-listening')).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_listening'))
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
    expect(fx.sendTurn).toHaveBeenCalledWith(expect.objectContaining({ message: 'read the first one', typed: 'read the first one' }))
    expect(draft()).toBe('open my mail and')
  })

  it('words that a model rewrote are sent, and not as the person\'s own', async () => {
    fx.polished = true
    const view = await draftThenSession()
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    act(() => shortcut())
    hears('open localhost:5173')
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(sent()).toBe('open localhost:5173')
    expect((fx.sendTurn.mock.calls[0][0] as { typed?: string }).typed).toBeUndefined()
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

  it('a field on a face that waits out of view for the window\'s room counts as hidden: the shortcut sends the words heard alone', async () => {
    await draftThenSession()
    const waiting = field().closest('[data-desktop-agent-face]') as HTMLElement
    waiting.setAttribute(AWAY_ATTR, '')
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

describe('desktop agent panel: Enter before the field shows', () => {
  const waiting = () => field().closest('[data-desktop-agent-face]') as HTMLElement
  const sent = () => fx.sendTurn.mock.calls.map(([turn]) => (turn as { message: string }).message)
  /** Time enough for an Enter that waits to go. */
  const painted = () => act(async () => { for (let n = 0; n < 3; n++) await afterPaint() })

  /** Words typed on a face that waits for the window's room, and Enter. */
  async function pressedEarly() {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    mount(state('idle'))
    await ready()
    act(() => { field().focus() })
    type('ok')
    waiting().setAttribute(AWAY_ATTR, '')
    enter()
    await painted()
    expect(sent()).toEqual([])
  }
  const shows = async () => {
    waiting().removeAttribute(AWAY_ATTR)
    await painted()
  }

  it.each([
    ['at once', () => {}],
    ['also after a key that changes no word', () => { fireEvent.keyDown(field(), { key: 'ArrowLeft', code: 'ArrowLeft' }) }],
    ['once, however often it was pressed', () => { enter(); enter() }],
  ])('sends the words as the field shows, %s', async (_how, meanwhile) => {
    await pressedEarly()
    act(meanwhile)
    await shows()
    await waitFor(() => expect(sent()).toEqual(['ok']))
    await painted()
    expect(sent()).toEqual(['ok'])
  })

  it.each([
    ['the words changed', () => { type('ok, but not yet') }],
    ['a letter was typed and taken back', () => { fireEvent.input(field(), { target: { value: 'ok!' } }); fireEvent.input(field(), { target: { value: 'ok' } }) }],
    ['a Stop was pressed', () => { shellStop() }],
    ['the field lost the keys', () => { field().blur(); field().focus() }],
    ['the panel hid', () => { panelHidden(); panelShown() }],
  ])('sends nothing when %s meanwhile, until the next Enter', async (_what, meanwhile) => {
    await pressedEarly()
    act(meanwhile)
    const words = (field() as HTMLInputElement).value
    await shows()
    expect(sent()).toEqual([])
    enter()
    await waitFor(() => expect(sent()).toEqual([words]))
  })

  it.each([
    ['sends words typed meanwhile', '', 'open Mail', ['open Mail']],
    ['sends words typed once the draft was taken out', 'open Notes', ['', 'open Mail'], ['open Mail']],
    ['sends no draft the page came with, which nobody has seen', 'open Notes', '', []],
    ['sends no such draft with words typed after it either', 'open Notes', 'open Notes and Mail', []],
    ['sends no such draft with a letter taken off it either', 'open Notes', 'open Note', []],
  ] as [string, string, string | string[], string[]][])('on a panel that is not shown yet %s', async (_what, draft, typed, goes) => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    if (draft) localStorage.setItem(UNSENT_WORDS_STORAGE_KEY, draft)
    mount(state('idle'))
    await ready()
    act(() => panelHidden())
    if (typed) for (const words of [typed].flat()) type(words)
    enter()
    await painted()
    expect(sent()).toEqual([])
    act(() => panelShown())
    await painted()
    await waitFor(() => expect(sent()).toEqual(goes))
    if (goes.length) return
    enter()
    await waitFor(() => expect(sent()).toEqual([typed || draft]))
  })
})

describe('desktop agent panel: a draft the page came with', () => {
  it('counts as seen once it was changed on the screen: Enter then waits for the field, and sends it', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    localStorage.setItem(UNSENT_WORDS_STORAGE_KEY, 'open Notes')
    mount(state('idle'))
    await ready()
    type('open Notes and Mail')
    const face = field().closest('[data-desktop-agent-face]') as HTMLElement
    face.setAttribute(AWAY_ATTR, '')
    enter()
    await act(async () => { await afterPaint() })
    expect(fx.sendTurn).not.toHaveBeenCalled()
    face.removeAttribute(AWAY_ATTR)
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(fx.sendTurn.mock.calls[0][0]).toMatchObject({ message: 'open Notes and Mail' })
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
  it('is at work at once, and neither shows nor says anything of the run before', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    const view = mount(state('idle'))
    await ready()
    // Its last step never returned, as when a Stop cut it.
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') })) })
    vi.spyOn(api, 'askDesktopAgent').mockImplementation(() => new Promise(() => {}))
    type('now read it back')
    enter()
    await viewIs('island')
    expect(screen.getByTestId('desktop-agent-now')).toHaveTextContent(i18nT('desktopAgent.panel.status_working'))
    expect(screen.queryByTestId('desktop-agent-reply')).toBeNull()
    expect(screen.getByTestId('desktop-agent-step-said')).toBeEmptyDOMElement()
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
