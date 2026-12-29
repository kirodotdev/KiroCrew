/**
 * How the person hides the desktop agent's panel with the pointer: the button
 * on the resting orb, which shows while the pointer is over it or the panel
 * has the keyboard; the one that ends the typing, listening and failed voice's
 * rows and a run's that did not get done; none beside a live run, on a card, on
 * the opened run or on an ending that goes by itself. It does what the Escape
 * that hides does, in a hands-free session at its first press, and a reply being
 * read stops too. Its line says so, and how the panel comes back: the button's
 * description, and a row of the face once the pointer or a keyboard rests on it. The menu
 * bar's way is `desktop-agent-hide.test.js`'s.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { bridge, endDesktopAgentPageCase, field, firstClick, fx, mount, panel, panelHidden, panelShown, press, ready, reply, resetDesktopAgentPageCase, shellStop, shortcut, SLOT, state, tool, type, viewIs } from '../../test/desktopAgentPageSetup'
import { appendSlotMessage, setQuestionCard, setVoicePlaying } from '../../store/chatSlice'
import { api } from '../../api/client'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { i18nT } from '../../i18n/t'
import { HIDE_TIP_MS } from './DesktopAgentHide'
import { INPUT_MODE_STORAGE_KEY } from './useDesktopAgentPanel'

beforeEach(() => {
  resetDesktopAgentPageCase()
  fx.stopVoice.mockReset()
  localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
})

afterEach(() => {
  vi.useRealTimers()
  fx.sendTurn.mockReset()
  endDesktopAgentPageCase()
})

const hide = () => screen.getByTestId('desktop-agent-hide')
const noHide = () => expect(screen.queryByTestId('desktop-agent-hide')).toBeNull()
const frame = () => screen.getByTestId('desktop-agent-frame')
const revealed = () => screen.getByTestId('desktop-agent-rest').dataset.revealed
/** A whole press of the pointer on *el*. */
const click = (el: Element) => { fireEvent.pointerDown(el, { pointerId: 1, button: 0 }); fireEvent.pointerUp(el, { pointerId: 1, button: 0 }); fireEvent.click(el, { detail: 1 }) }

/** The panel at rest: the icon. */
async function rest() {
  fx.attends = false
  const view = mount(state('idle'))
  await ready()
  await viewIs('orb')
  return view
}

/** The panel listening hands-free. */
async function session() {
  localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
  const view = mount(state('idle'))
  await ready()
  await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
  act(() => shortcut())
  await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ listening: true })))
  return view
}

/** A run that ends as *how*. */
async function ended(how: 'done' | 'not-done') {
  const view = mount(state('running'))
  await viewIs('mark')
  noHide()
  act(() => {
    view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
    view.store.dispatch(appendSlotMessage({ slot: SLOT, message: how === 'done' ? reply('Milk is on the list.') : { role: 'tool', content: 'Refused: computer_click', cls: 'msg msg-t', meta: { tool_call_id: 'call-1' } } as never }))
    view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } })
  })
  await waitFor(() => expect(screen.getByTestId('desktop-agent-mark-face')).toHaveAttribute('data-ending', how))
  return view
}

describe('desktop agent panel: the button that hides the resting orb', () => {
  it('shows beside the ghost while the pointer is over the panel, goes after it, and moves nothing', async () => {
    await rest()
    const orb = screen.getByTestId('desktop-agent-orb')
    expect(revealed()).toBe('false')
    // Off the screen, and still there for a screen reader, after the ghost.
    expect(hide()).toHaveClass('sr-only')
    expect(hide()).toHaveAccessibleName(i18nT('desktopAgent.panel.hide'))
    expect(orb.compareDocumentPosition(hide()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    fireEvent.pointerEnter(frame(), { pointerType: 'mouse' })
    await waitFor(() => expect(revealed()).toBe('true'))
    expect(hide()).not.toHaveClass('sr-only')
    expect(hide()).toHaveClass('size-6')
    // The slot's column, right of the ghost's 36 pt, whose control stays as it was.
    expect(screen.getByTestId('desktop-agent-rest-row')).toHaveClass('pl-10', 'h-9')
    expect(screen.getByTestId('desktop-agent-orb')).toBe(orb)
    expect(orb).toHaveClass('absolute', 'top-0', 'left-0', 'size-9')
    expect(orb).not.toContainElement(hide())
    fireEvent.pointerLeave(frame(), { pointerType: 'mouse' })
    await waitFor(() => expect(revealed()).toBe('false'))
    expect(bridge.hidePanel).not.toHaveBeenCalled()
  })

  it('shows while the person has the keyboard in the panel, and not once the window lost it', async () => {
    await rest()
    // The window gives the focus back to what has it: nobody asked for anything.
    act(() => { screen.getByTestId('desktop-agent-orb').focus(); })
    fireEvent.pointerDown(document.body)
    expect(revealed()).toBe('false')
    press({ key: 'Tab', code: 'Tab' })
    act(() => { hide().focus() })
    await viewIs('pill')
    act(() => { fireEvent.blur(window) })
    await viewIs('orb')
    expect(revealed()).toBe('false')
  })

  it('a press hides the panel and opens nothing; shown again, the panel rests with no button', async () => {
    await rest()
    fireEvent.pointerEnter(frame(), { pointerType: 'mouse' })
    await waitFor(() => expect(revealed()).toBe('true'))
    click(hide())
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
    expect(panel()).toHaveAttribute('data-view', 'orb')
    expect(fx.startVoice).not.toHaveBeenCalled()
    // The window went under the pointer, which says no leave.
    act(() => panelHidden())
    expect(revealed()).toBe('false')
    act(() => panelShown())
    expect(revealed()).toBe('false')
    // A summons brings the input back.
    act(() => shortcut())
    await viewIs('pill')
  })
})

describe('desktop agent panel: an older app, whose window keeps its center', () => {
  it('has no button on the resting ghost, which a hover leaves as it is, and keeps the one on the typing row', async () => {
    delete (bridge as { pinsPanelOrigin?: boolean }).pinsPanelOrigin
    fx.attends = false
    mount(state('idle'))
    await ready()
    act(() => shortcut())
    await viewIs('pill')
    expect(hide()).toBeInTheDocument()
    act(() => { fireEvent.blur(window) })
    await viewIs('orb')
    vi.useFakeTimers()
    fireEvent.pointerEnter(frame(), { pointerType: 'mouse' })
    act(() => { vi.advanceTimersByTime(1_000) })
    expect(revealed()).toBe('false')
    noHide()
  })
})

describe('desktop agent panel: the button that hides the other faces', () => {
  it('ends the typing row, always in view, and keeps the draft', async () => {
    mount(state('idle'))
    await ready()
    type('open Notes')
    expect(hide()).not.toHaveClass('sr-only')
    expect([...screen.getByTestId('desktop-agent-field-row').querySelectorAll('button')].at(-1)).toBe(hide())
    click(hide())
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
    expect(field()).toHaveValue('open Notes')
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })

  it('after a run the typing row holds New until there are words, then Send in its place: three buttons at most, the way to hide in a group of its own', async () => {
    const view = await ended('done')
    // Read on its face, so a summons is for the next request.
    act(() => shortcut())
    await viewIs('pill')
    const row = () => [...screen.getByTestId('desktop-agent-field-row').querySelectorAll('button')].map(b => b.dataset.testid)
    const group = () => hide().closest('[data-desktop-agent-group="panel"]')
    expect(group()).toHaveClass('border-l')
    expect(row()).toEqual(['desktop-agent-new', 'desktop-agent-mode', 'desktop-agent-hide'])
    type('and eggs')
    expect(row()).toEqual(['desktop-agent-send', 'desktop-agent-mode', 'desktop-agent-hide'])
    expect(hide().closest('[data-desktop-agent-group="panel"]')?.querySelectorAll('button')).toHaveLength(1)
    // Behind a hairline from two other buttons, New and the switch or Send and the switch.
    expect(group()).toHaveClass('border-l')
    type('')
    expect(row()).toEqual(['desktop-agent-new', 'desktop-agent-mode', 'desktop-agent-hide'])
    view.unmount()
  })

  it('ends a start of listening still waiting for the microphone, which then records nothing', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    mount(state('idle'))
    await ready()
    let allow: (status: string) => void = () => {}
    bridge.getMicStatus.mockImplementationOnce(() => new Promise(resolve => { allow = resolve }))
    act(() => shortcut())
    await waitFor(() => expect(bridge.getMicStatus).toHaveBeenCalled())
    click(hide())
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
    await act(async () => { allow('granted') })
    expect(fx.startVoice).not.toHaveBeenCalled()
  })

  it.each([['listening', false], ['reading a reply aloud', true]] as const)('one press ends a hands-free session that is %s, and hides', async (_name, speaks) => {
    const view = await session()
    if (speaks) act(() => { view.store.dispatch(setVoicePlaying(true)) })
    fx.stopSpeaking.mockClear()
    click(hide())
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
    expect(fx.stopSpeaking).toHaveBeenCalled()
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false })))
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })

  it('stands on a failed voice\'s face too', async () => {
    const view = await session()
    act(() => {
      fx.voiceError = 'The microphone stopped.'
      fx.setRecording?.(false)
    })
    await screen.findByTestId('desktop-agent-voice-failed')
    click(hide())
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
    view.unmount()
  })

  it('a run that did not get done has it, and its press opens nothing', async () => {
    await ended('not-done')
    click(hide())
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
    expect(panel()).toHaveAttribute('data-view', 'mark')
  })

  it('a done run, which goes by itself, and an opened one have none', async () => {
    await ended('done')
    noHide()
    fireEvent.click(screen.getByTestId('desktop-agent-mark'))
    await viewIs('island')
    noHide()
  })

  it('a live run has Stop there and no such button, opened or not', async () => {
    mount(state('running'))
    await viewIs('mark')
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
    noHide()
    press({ key: 'ArrowDown', code: 'ArrowDown' })
    await viewIs('island')
    noHide()
  })

  it('a card that waits for an answer has none, an approval or a question', async () => {
    fx.approval = { pendingApproval: { role: 'permission', content: '' }, approvalLabel: 'Click in Notes' }
    const view = mount(state('running'))
    await screen.findByTestId('desktop-agent-approval')
    noHide()
    view.unmount()
    fx.approval = {}
    const next = mount(state('idle'))
    await ready()
    act(() => { next.store.dispatch(setQuestionCard({ slot: SLOT, questions: [{ question: 'Which note?', options: [{ label: 'Groceries' }] }], ts: 1 } as never)) })
    await viewIs('island')
    noHide()
  })
})

describe('desktop agent panel: the click that activates its window', () => {
  /** What is at each place of a click: where it goes down, and where it comes up. */
  const click1 = (down: Element, up: Element = down) => {
    document.elementFromPoint = x => (x === 1 ? down : up)
    act(() => firstClick({ down: true, x: 1, y: 18 }))
    act(() => firstClick({ down: false, x: 2, y: 18 }))
  }
  afterEach(() => { delete (document as { elementFromPoint?: unknown }).elementFromPoint })

  it('presses the button that hides the panel, its icon too', async () => {
    await rest()
    click1(hide().querySelector('svg') as Element)
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
  })

  it.each([['its ghost', 'desktop-agent-mark'], ['its words', 'desktop-agent-chip-word']])('opens a run with its field: %s', async (_where, id) => {
    mount(state('running'))
    await viewIs('mark')
    click1(screen.getByTestId('desktop-agent-stop'), screen.getByTestId(id))
    click1(screen.getByTestId('desktop-agent-stop'))
    await viewIs('mark')
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    click1(screen.getByTestId(id))
    await viewIs('island')
    expect(field()).toBeInTheDocument()
  })

  it('only when it went down and came up on it', async () => {
    await rest()
    const orb = screen.getByTestId('desktop-agent-orb')
    click1(orb, hide())
    click1(hide(), orb)
    // A release alone, as after the press of another button.
    act(() => firstClick({ down: false, x: 2, y: 18 }))
    expect(bridge.hidePanel).not.toHaveBeenCalled()
    click1(hide())
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
  })

  it('on the copy the person sees while the face waits for the window\'s room', async () => {
    mount(state('idle'))
    await ready()
    const box = new DOMRect(100, 6, 24, 24)
    const own = HTMLElement.prototype.getBoundingClientRect
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      if (this.hasAttribute('data-desktop-agent-hide')) return box
      return this.dataset.desktopAgentFace ? new DOMRect(0, 0, 272, 36) : own.call(this)
    })
    fx.held = true
    type('a draft')
    const layer = screen.getByTestId('desktop-agent-leaving')
    await waitFor(() => expect(layer.childElementCount).toBeGreaterThan(0))
    document.elementFromPoint = () => layer
    act(() => { firstClick({ down: true, x: 60, y: 18 }); firstClick({ down: false, x: 110, y: 18 }) })
    expect(bridge.hidePanel).not.toHaveBeenCalled()
    act(() => { firstClick({ down: true, x: 110, y: 18 }); firstClick({ down: false, x: 110, y: 18 }) })
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
  })

  it('is input on the panel as it goes down, wherever it is, so the run is not paused for it', async () => {
    mount(state('running'))
    await viewIs('mark')
    vi.mocked(api.noteDesktopAgentPanelInput).mockClear()
    document.elementFromPoint = () => screen.getByTestId('desktop-agent-mark-face')
    act(() => firstClick({ down: true, x: 90, y: 18 }))
    expect(api.noteDesktopAgentPanelInput).toHaveBeenCalledTimes(1)
    act(() => firstClick({ down: false, x: 90, y: 18 }))
    expect(api.noteDesktopAgentPanelInput).toHaveBeenCalledTimes(1)
  })

  it.each(['desktop-agent-send', 'desktop-agent-mode', 'desktop-agent-field'])('presses nothing else on the typing row: %s', async id => {
    mount(state('idle'))
    await ready()
    type('an unfinished draft')
    click1(screen.getByTestId(id))
    await act(async () => {})
    expect(fx.sendTurn).not.toHaveBeenCalled()
    expect(fx.startVoice).not.toHaveBeenCalled()
    expect(bridge.hidePanel).not.toHaveBeenCalled()
    expect(field()).toHaveValue('an unfinished draft')
  })

  it('neither the ghost nor a run\'s Stop', async () => {
    const view = await rest()
    click1(screen.getByTestId('desktop-agent-orb'))
    expect(panel()).toHaveAttribute('data-view', 'orb')
    view.unmount()
    fx.attends = true
    mount(state('running'))
    await viewIs('mark')
    click1(screen.getByTestId('desktop-agent-stop'))
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
  })
})

describe('desktop agent panel: a recording the shortcut sent, still written down', () => {
  /** One capture into the field, sent by the shortcut: its words come later. */
  async function sent() {
    fx.streaming = false
    const view = await session()
    fx.stopVoice.mockImplementation((intent?: string) => { if (intent === 'send') fx.sendWaits = true })
    act(() => shortcut())
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: true, listening: false })))
    return view
  }

  it('keeps the panel as a run does: no button, and the app knows it as live, until it settles', async () => {
    await sent()
    noHide()
    fx.sendWaits = false
    act(() => { fx.setRecording?.(true) })
    act(() => { fx.setRecording?.(false) })
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false })))
    expect(hide()).toBeInTheDocument()
  })

  it('shows on the icon as a send on its way', async () => {
    fx.attends = false
    await sent()
    expect(screen.getByTestId('desktop-agent-panel')).toHaveAttribute('data-view', 'orb')
    expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-ring', 'sending')
  })

  it('Escape leaves the panel too', async () => {
    await sent()
    press({ key: 'Escape', code: 'Escape' })
    expect(bridge.hidePanel).not.toHaveBeenCalled()
  })

  it('takes the button\'s line with the button, and it does not come back under a pointer that stayed', async () => {
    fx.streaming = false
    await session()
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      return this.dataset.testid === 'desktop-agent-hide' ? new DOMRect(100, 6, 24, 24) : new DOMRect(0, 0, 0, 0)
    })
    vi.useFakeTimers()
    act(() => { document.dispatchEvent(new MouseEvent('pointermove', { clientX: 110, clientY: 18 })) })
    act(() => { vi.advanceTimersByTime(HIDE_TIP_MS) })
    expect(screen.getByTestId('desktop-agent-hide-tip')).toBeInTheDocument()
    fx.stopVoice.mockImplementation((intent?: string) => { if (intent === 'send') fx.sendWaits = true })
    act(() => shortcut())
    noHide()
    expect(screen.queryByTestId('desktop-agent-hide-tip')).toBeNull()
    act(() => shellStop())
    act(() => { vi.advanceTimersByTime(HIDE_TIP_MS * 2) })
    expect(hide()).toBeInTheDocument()
    expect(screen.queryByTestId('desktop-agent-hide-tip')).toBeNull()
  })

  it('a Stop from the menu bar takes the send back', async () => {
    await sent()
    fx.stopVoice.mockClear()
    act(() => shellStop())
    expect(fx.stopVoice).toHaveBeenCalledWith(undefined)
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false })))
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })
})

describe('desktop agent panel: the line that says what the button does', () => {
  const SHORTCUT = 'Alt+Space'
  const line = () => screen.queryByTestId('desktop-agent-hide-tip')
  /** The pointer at *x*, *y*, with the button laid out at 100 to 124 by 6 to 30. */
  const pointerAt = (x: number, y: number) => act(() => { document.dispatchEvent(new MouseEvent('pointermove', { clientX: x, clientY: y })) })
  const wait = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })
  beforeEach(() => {
    const own = HTMLElement.prototype.getBoundingClientRect
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      return this.dataset.testid === 'desktop-agent-hide' ? new DOMRect(100, 6, 24, 24) : own.call(this)
    })
  })

  /** The app's answer: the shortcut it holds, and whether its icon is shown. */
  const app = (registered: string, menuBarIcon: boolean) => ({ enabled: true, hotkey: SHORTCUT, suggested: SHORTCUT, offered: true, registered, menuBarIcon })

  it('names one way back that works now: the shortcut the app holds, else the menu bar while its icon shows, else none', async () => {
    mount(state('idle'))
    await ready()
    await waitFor(() => expect(hide()).toHaveAccessibleDescription('Hide. Open it again with Alt+Space.'))
    // Another program holds the stored shortcut now.
    bridge.getConfig.mockResolvedValue(app('', true))
    act(() => panelShown())
    await waitFor(() => expect(hide()).toHaveAccessibleDescription('Hide. Open it again from the menu bar.'))
    // The person turned the icon off too.
    bridge.getConfig.mockResolvedValue(app('', false))
    act(() => panelShown())
    await waitFor(() => expect(hide()).toHaveAccessibleDescription('Hide.'))
    // The shortcut alone is a way back.
    bridge.getConfig.mockResolvedValue(app(SHORTCUT, false))
    act(() => panelShown())
    await waitFor(() => expect(hide()).toHaveAccessibleDescription('Hide. Open it again with Alt+Space.'))
  })

  it('promises nothing on an app that does not say which ways work', async () => {
    bridge.getConfig.mockResolvedValue({ enabled: true, hotkey: SHORTCUT, suggested: SHORTCUT, offered: true })
    mount(state('idle'))
    await ready()
    await waitFor(() => expect(bridge.getConfig).toHaveBeenCalled())
    await act(async () => {})
    expect(hide()).toHaveAccessibleDescription('Hide.')
  })

  it('reads the ways again as the pointer comes onto the button, while the panel stays open', async () => {
    mount(state('idle'))
    await ready()
    await waitFor(() => expect(hide()).toHaveAccessibleDescription(/Alt\+Space/))
    bridge.getConfig.mockResolvedValue(app('', true))
    pointerAt(110, 18)
    await waitFor(() => expect(line()).toHaveTextContent(/^Hide\. Open it again from the menu bar\.$/))
  })

  it('says Stop and hide while the panel listens or reads aloud, and a press stops a reply with no session open', async () => {
    const view = await session()
    await waitFor(() => expect(hide()).toHaveAccessibleDescription('Stop and hide. Open it again with Alt+Space.'))
    view.unmount()
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    const typing = mount(state('idle'))
    await ready()
    act(() => { typing.store.dispatch(setVoicePlaying(true)) })
    expect(hide()).toHaveAccessibleDescription(/^Stop and hide\./)
    fx.stopSpeaking.mockClear()
    click(hide())
    expect(fx.stopSpeaking).toHaveBeenCalled()
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
  })

  it('says what it does after half a second, and names a way back only once this hover\'s read answered', async () => {
    mount(state('idle'))
    await ready()
    await waitFor(() => expect(hide()).toHaveAccessibleDescription(/Alt\+Space/))
    let answer: (config: unknown) => void = () => {}
    bridge.getConfig.mockImplementation(() => new Promise(resolve => { answer = resolve }))
    vi.useFakeTimers()
    pointerAt(110, 18)
    wait(HIDE_TIP_MS)
    expect(line()).toHaveTextContent(/^Hide\.$/)
    const first = answer
    // Off and on again: the read before is not this hover's.
    pointerAt(90, 18)
    pointerAt(110, 18)
    wait(HIDE_TIP_MS)
    await act(async () => { first(app(SHORTCUT, true)) })
    expect(line()).toHaveTextContent(/^Hide\.$/)
    await act(async () => { answer(app('', true)) })
    expect(line()).toHaveTextContent(/^Hide\. Open it again from the menu bar\.$/)
  })

  it('shows as the face\'s last row once the pointer rested on the button, and goes with it', async () => {
    mount(state('idle'))
    await ready()
    await waitFor(() => expect(hide()).toHaveAccessibleDescription(/Alt\+Space/))
    vi.useFakeTimers()
    pointerAt(110, 18)
    wait(HIDE_TIP_MS - 1)
    expect(line()).toBeNull()
    wait(1)
    await act(async () => {})
    expect(line()).toHaveTextContent('Hide. Open it again with Alt+Space.')
    // As wide as the face, so the button stays where the pointer is.
    expect(line()).toHaveClass('w-0', 'min-w-full')
    // A move on the button keeps it; one off it takes it away at once.
    pointerAt(120, 20)
    expect(line()).not.toBeNull()
    pointerAt(90, 18)
    expect(line()).toBeNull()
    // A pointer that only passes shows nothing.
    pointerAt(110, 18)
    wait(HIDE_TIP_MS / 2)
    pointerAt(90, 18)
    wait(HIDE_TIP_MS)
    expect(line()).toBeNull()
  })

  it('at rest it shows under the ghost and the button, and is gone as the panel hides', async () => {
    await rest()
    fireEvent.pointerEnter(frame(), { pointerType: 'mouse' })
    await waitFor(() => expect(revealed()).toBe('true'))
    vi.useFakeTimers()
    pointerAt(110, 18)
    wait(HIDE_TIP_MS)
    expect(screen.getByTestId('desktop-agent-rest')).toContainElement(line())
    act(() => panelHidden())
    expect(line()).toBeNull()
  })

  it.each([
    ['at 100 %, with room', 1, 0, 1440, 700, '240px'],
    // 504 points right of the orb are 168 CSS pixels at 300 %.
    ['at 300 % on a display 900 points wide', 3, 0, 900, 396, '168px'],
    ['on a display right of another', 3, 1440, 900, 1836, '168px'],
  ])('at rest it is no wider than the room on its right, so the window need not move under the pointer: %s', async (_name, zoom, availLeft, availWidth, screenX, width) => {
    vi.spyOn(window, 'screenX', 'get').mockReturnValue(screenX)
    vi.stubGlobal('screen', { availLeft, availWidth })
    vi.stubGlobal('innerWidth', 70)
    vi.stubGlobal('outerWidth', 70 * zoom)
    onTestFinished(() => { vi.unstubAllGlobals() })
    await rest()
    fireEvent.pointerEnter(frame(), { pointerType: 'mouse' })
    await waitFor(() => expect(revealed()).toBe('true'))
    vi.useFakeTimers()
    pointerAt(110, 18)
    wait(HIDE_TIP_MS)
    expect(line()).toHaveStyle({ maxWidth: width })
  })
})
