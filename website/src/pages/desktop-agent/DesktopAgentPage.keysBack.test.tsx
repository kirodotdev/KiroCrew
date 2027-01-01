/**
 * The keyboard on the desktop agent's panel during a run (`useKeysBack`, `useFirstClick`):
 * words that were sent and an answer by a click give it back to the window the person was in,
 * and the click on the next card answers that one at once, unless the person pressed anything
 * elsewhere since.
 * Then, and on a control in the time it takes no press in, the click only brings the keys,
 * but for what every first click does. Which window has them, and the click itself, are the
 * app's (`desktop-agent-front-return.test.js`, `desktop-agent-hide.test.js`).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { bridge, endDesktopAgentPageCase, enter, field, firstClick, fx, mount, press, pressOn, ready, resetDesktopAgentPageCase, runningStore, sendDispatched, SLOT, state, summon, type, viewIs, windowKeys } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
import { appendSlotMessage, resolveNativeApprovalRows, setQuestionCard } from '../../store/chatSlice'
import { actAs } from './desktopAgentActs'
import { INPUT_MODE_STORAGE_KEY } from './useDesktopAgentPanel'

let pressed = 40
/** What the gateway says of the presses. */
let count: () => Promise<number | null>
beforeEach(() => {
  resetDesktopAgentPageCase()
  fx.sendTurn.mockReset().mockImplementation(sendDispatched)
  localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
  fx.attends = false
  pressed = 40
  count = async () => pressed
  vi.spyOn(api, 'desktopAgentPresses').mockImplementation(() => count())
})
afterEach(() => {
  delete (document as { elementFromPoint?: unknown }).elementFromPoint
  endDesktopAgentPageCase()
})

const allow = () => screen.getByTestId('desktop-agent-allow')
type View = ReturnType<typeof mount>
/** A run at the card *id*, with the keys on the panel. */
async function atCard(view: View, id: string) {
  act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'permission', content: 'Click in Notes', cls: 'msg msg-p', meta: { approval_id: id, tool_call_id: `call-${id}` } } })) })
  await screen.findByTestId('desktop-agent-approval')
}
async function answer(view: View, id: string) {
  act(() => { view.store.dispatch(resolveNativeApprovalRows({ id, slot: SLOT, decision: 'approved' })) })
  await waitFor(() => expect(screen.queryByTestId('desktop-agent-approval')).toBeNull())
}
/** A run the person looks at: they clicked its icon, and the pointer stays on the panel. */
async function lookedAt(store?: Parameters<typeof mount>[1]) {
  windowKeys.here = false
  const view = mount(state('running'), store)
  await viewIs('mark')
  fireEvent.click(screen.getByTestId('desktop-agent-orb'))
  await viewIs('island')
  fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
  return view
}
/** Such a run with *words* typed in its field, which the click on it brought the keys to. */
async function typedTo(words: string, store?: Parameters<typeof mount>[1]) {
  await lookedAt(store)
  windowKeys.here = true
  pressOn(field())
  fireEvent.click(field(), { detail: 1 })
  type(words)
  await act(async () => {})
  expect(bridge.giveKeys).not.toHaveBeenCalled()
}
const byEnter = () => { enter(); fireEvent.keyUp(field(), { key: 'Enter', code: 'Enter' }) }
const byClick = () => { fireEvent.click(screen.getByTestId('desktop-agent-send'), { detail: 1 }) }
/** Such a run whose first card the person answered with a click, at the next one. */
async function atNextCard() {
  const view = await lookedAt()
  await atCard(view, 'ap-1')
  windowKeys.here = true
  fireEvent.click(allow(), { detail: 1 })
  expect(bridge.giveKeys).not.toHaveBeenCalled()
  await answer(view, 'ap-1')
  await waitFor(() => expect(bridge.giveKeys).toHaveBeenCalledTimes(1))
  expect(windowKeys.here).toBe(false)
  await atCard(view, 'ap-2')
  return view
}
/** The click that activates the panel's window, on *el*, and what follows from it. */
async function firstClickOn(el: Element) {
  document.elementFromPoint = () => el
  await act(async () => { firstClick({ down: true, x: 1, y: 1 }) })
  await act(async () => { firstClick({ down: false, x: 1, y: 1 }) })
}

describe('desktop agent panel: the keyboard during a run', () => {
  it('goes back once a card is answered by a click, and the next card then takes one click', async () => {
    await atNextCard()
    pressed += 1
    await firstClickOn(allow())
    expect(bridge.pressAgain).toHaveBeenCalledTimes(1)
  })

  it.each([['Enter', byEnter], ['a click on Send', byClick]])('goes back once words to the turn that runs were sent by %s', async (_by, send) => {
    await typedTo('the second window', runningStore())
    send()
    await waitFor(() => expect(bridge.giveKeys).toHaveBeenCalledTimes(1))
    expect(fx.sendTurn.mock.calls).toEqual([[expect.objectContaining({ steer: true, message: 'the second window' })]])
  })

  it('goes back once a request that waits its turn was sent', async () => {
    vi.spyOn(api, 'askDesktopAgent').mockImplementation(async () => ({ ok: true, slot: 'desktop-2', session_key: 'session-2', stops: 0, waits: true }))
    fx.sendTurn.mockImplementation(async () => ({ status: 'queued', body: {} }))
    await typedTo('then open Mail')
    byEnter()
    await waitFor(() => expect(bridge.giveKeys).toHaveBeenCalledTimes(1))
    expect(fx.sendTurn.mock.calls).toEqual([[expect.objectContaining({ slot: 'desktop-2', message: 'then open Mail' })]])
  })

  it.each<[string, () => Promise<unknown>]>([
    ['words to the turn that runs', () => typedTo('the second window', runningStore())],
    ['the words of a first request', async () => { fx.attends = true; mount(state('idle')); await ready(); act(() => { summon() }); await screen.findByTestId('desktop-agent-field'); type('the second window') }],
  ])('stays here while %s go out, and with them once they came back', async (_what, typed) => {
    let refuse = () => {}
    fx.sendTurn.mockImplementation(() => new Promise(resolve => { refuse = () => resolve({ status: 'refused', body: {} }) }))
    await typed()
    byEnter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(field().value).toBe(''))
    await act(async () => {})
    expect(bridge.giveKeys).not.toHaveBeenCalled()
    await act(async () => { refuse() })
    await screen.findByTestId('desktop-agent-error')
    expect(field().value).toBe('the second window')
    expect(bridge.giveKeys).not.toHaveBeenCalled()
  })

  it.each([['a key', 0, 0], ['a click', 1, 1]])('a question answered by %s is a card as any other', async (_by, detail, times) => {
    const view = await lookedAt(runningStore())
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, card_id: 'card-1', native: true, questions: [{ question: 'Which note?', options: [{ label: 'Groceries' }, { label: 'Work' }] }] })) })
    windowKeys.here = true
    fireEvent.click(await screen.findByText('Work'), { detail })
    fireEvent.click(screen.getByText('Submit'), { detail })
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.queryByText('Which note?')).toBeNull())
    await act(async () => {})
    expect(bridge.giveKeys).toHaveBeenCalledTimes(times)
  })

  it('stays here while the person is in the field again before the send is through', async () => {
    let through = () => {}
    fx.sendTurn.mockImplementation(() => new Promise(resolve => { through = () => { void sendDispatched().then(resolve) } }))
    await typedTo('the second window', runningStore())
    byEnter()
    await waitFor(() => expect(field().value).toBe(''))
    fireEvent.click(field(), { detail: 1 })
    await act(async () => { through() })
    expect(bridge.giveKeys).not.toHaveBeenCalled()
    type('and Mail')
    byEnter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(2))
    await act(async () => { through() })
    await waitFor(() => expect(bridge.giveKeys).toHaveBeenCalledTimes(1))
  })

  it('stays gone once the person clicked or typed elsewhere: the click only brings it', async () => {
    await atNextCard()
    pressed += 2
    await firstClickOn(allow())
    expect(bridge.pressAgain).not.toHaveBeenCalled()
  })

  it('a control that takes no press yet takes none of these either', async () => {
    await atNextCard()
    pressed += 1
    allow().setAttribute('aria-disabled', 'true')
    await firstClickOn(allow())
    expect(bridge.pressAgain).not.toHaveBeenCalled()
  })

  it.each<[string, (was: HTMLElement) => void]>([
    ['another control', () => { document.elementFromPoint = () => screen.getByTestId('desktop-agent-deny') }],
    ['the same one with another name', was => { was.setAttribute('aria-label', 'Resume') }],
    ['the same one that sends other words', was => { for (const [name, value] of Object.entries(actAs('send', 'other words'))) was.setAttribute(name, value) }],
  ])('a place with %s once the presses are counted takes no click', async (_what, change) => {
    await atNextCard()
    let answer = (_count: number) => {}
    count = () => new Promise(resolve => { answer = resolve })
    await firstClickOn(allow())
    change(allow())
    await act(async () => { answer(pressed + 1) })
    expect(bridge.pressAgain).not.toHaveBeenCalled()
  })

  const again = () => {
    document.elementFromPoint = () => document.body
    firstClick({ down: true, x: 9, y: 9 })
    firstClick({ down: false, x: 9, y: 9 })
  }
  it.each<[string, () => void, boolean]>([
    ['clicks elsewhere on the panel', () => { fireEvent.pointerDown(document.body) }, false],
    ['presses a key there', () => { fireEvent.keyDown(document.body, { key: 'Shift', code: 'ShiftLeft' }) }, false],
    ['presses a key there before the button is up', () => { fireEvent.keyDown(document.body, { key: 'Shift', code: 'ShiftLeft' }) }, true],
    ['left, and activates it again with a click', again, false],
  ])('a first click that still waits does nothing once the person %s', async (_what, goesOn, held) => {
    mount(state('running'))
    await viewIs('mark')
    await waitFor(() => expect(bridge.giveKeys).toHaveBeenCalled())
    let answered = (_count: number | null) => {}
    count = () => new Promise(resolve => { answered = resolve })
    const orb = screen.getByTestId('desktop-agent-orb')
    document.elementFromPoint = () => orb
    act(() => { firstClick({ down: true, x: 1, y: 1 }) })
    if (held) act(goesOn)
    act(() => { firstClick({ down: false, x: 1, y: 1 }) })
    if (!held) act(goesOn)
    await act(async () => { answered(null) })
    await viewIs('mark')
  })

  it('the app is not asked for the click that waits once another one activated the panel: it would send that one', async () => {
    await atNextCard()
    let answered = (_count: number) => {}
    count = () => new Promise(resolve => { answered = resolve })
    await firstClickOn(allow())
    await firstClickOn(allow())
    await act(async () => { answered(pressed + 1) })
    expect(bridge.pressAgain).not.toHaveBeenCalled()
  })

  it('a click whose card went before the presses are counted does not answer the card after it', async () => {
    const view = await atNextCard()
    const clicked = allow()
    let answered = (_count: number) => {}
    count = () => new Promise(resolve => { answered = resolve })
    await firstClickOn(clicked)
    await answer(view, 'ap-2')
    await atCard(view, 'ap-3')
    document.elementFromPoint = () => allow()
    expect(allow().getAttribute('aria-label') ?? allow().textContent).toBe(clicked.getAttribute('aria-label') ?? clicked.textContent)
    await act(async () => { answered(pressed + 1) })
    expect(bridge.pressAgain).not.toHaveBeenCalled()
  })

  it('stays here once a card is answered by a key', async () => {
    const view = await lookedAt()
    await atCard(view, 'ap-1')
    windowKeys.here = true
    press({ key: 'Tab', code: 'Tab' })
    act(() => { allow().focus() })
    fireEvent.keyDown(allow(), { key: 'Enter', code: 'Enter' })
    fireEvent.click(allow())
    fireEvent.keyUp(allow(), { key: 'Enter', code: 'Enter' })
    await answer(view, 'ap-1')
    await act(async () => {})
    expect(bridge.giveKeys).not.toHaveBeenCalled()
  })

  it.each<[string, number, boolean, 'mark' | 'island']>([
    ['the click the app sends', 1, true, 'mark'],
    ['the page itself, when that came too late', 1, false, 'island'],
    ['the page itself', 2, true, 'island'],
  ])('what every first click does is done once, by %s', async (_by, since, sent, view) => {
    vi.mocked(bridge.pressAgain!).mockResolvedValue(sent)
    mount(state('running'))
    await viewIs('mark')
    await waitFor(() => expect(bridge.giveKeys).toHaveBeenCalled())
    pressed += since
    await firstClickOn(screen.getByTestId('desktop-agent-orb'))
    await viewIs(view)
    expect(bridge.pressAgain).toHaveBeenCalledTimes(since === 1 ? 1 : 0)
  })
})
