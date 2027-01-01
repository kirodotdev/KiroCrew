/**
 * The size of the panel's icon: the one the app keeps, drawn from the first measure on and told
 * with the panel's size; the grip on the icon that changes it by a drag, by the keys and back to
 * the usual one by a double press; the window's room, taken once as a change begins and given
 * back however it ends; the pill centered on it, also after the button that hides kept it in its place;
 * and a press on the grip that is none on the icon, and leaves Stop one click away. An app that
 * keeps no size has the icon as it was and no grip.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { bridge, endDesktopAgentPageCase, escape, firstClick, fx, mount, panel, panelHidden, panelShown, ready, resetDesktopAgentPageCase, runningStore, SLOT, state, viewIs, windowKeys } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
import { appendSlotMessage } from '../../store/chatSlice'
import { i18nT } from '../../i18n/t'

const USUAL = 112
/** What the window is told while the size changes: the room of the largest icon and the widest pill. */
const ROOM = { width: 584, height: 360, icon: 224 }
/** The pill lays out 272 by 44 when it is not drawn back. */
let pill = { width: 272, height: 44 }
/** How often anything was pressed on this computer. */
let pressed = 40

const zoom = () => Number(document.documentElement.style.getPropertyValue('--da-orb-zoom') || USUAL / 36)
const drawn = () => Math.round(36 * zoom() * 100) / 100
const grip = () => screen.getByRole('slider', { name: i18nT('desktopAgent.icon_size') })
const told = () => bridge.setPanelSize.mock.calls.map(([size]) => size as { width: number; height: number; icon: number })
/** What the window holds with the icon at *icon* and the pill beside it. */
const natural = (icon: number) => ({ width: icon + 8 + pill.width, height: Math.max(icon, pill.height), icon })
/** The window has answered and the frame after it was drawn, in which the size is told again for its shadow. */
const settle = () => act(async () => { for (let frame = 0; frame < 3; frame += 1) await new Promise(resolve => { requestAnimationFrame(resolve) }) })
/** *width*: the whole display, wider than its work area with a Dock at its right. */
const onDisplay = (availWidth: number, availHeight: number, width = availWidth) => vi.stubGlobal('screen', { availLeft: 0, availWidth, availHeight, width })

/** The app keeps *size* for the icon. */
function keeps(size: number) {
  let kept = size
  Object.assign(bridge, { iconSize: () => ({ size: kept, least: 36, most: 224, usual: USUAL }), keepIconSize: vi.fn((next: number) => { kept = next }) })
}
async function shown(size = USUAL, run: Parameters<typeof state>[0] = 'idle', store?: ReturnType<typeof runningStore>) {
  keeps(size)
  mount(state(run), store)
  await ready()
  await waitFor(() => expect(told().at(-1)).toEqual(natural(size)))
  await settle()
  bridge.setPanelSize.mockClear()
}

const at = (x: number, y: number, buttons = 1) => ({ pointerId: 1, pointerType: 'mouse', button: 0, buttons, screenX: x, screenY: y, clientX: x, clientY: y })
const down = () => fireEvent.pointerDown(grip(), at(800, 100))
const move = (by: number) => fireEvent.pointerMove(window, at(800 + by, 100 + by))
const up = (by: number) => { fireEvent.pointerUp(window, at(800 + by, 100 + by, 0)); fireEvent.click(grip()) }
/** *by* right and as much down, once the window has the room. */
async function drag(by: number) {
  down()
  move(by)
  await settle()
}

beforeEach(() => {
  resetDesktopAgentPageCase()
  pill = { width: 272, height: 44 }
  onDisplay(1512, 900)
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    const icon = drawn()
    if (this.dataset.testid === 'desktop-agent-hide') return new DOMRect(300, 6, 24, 24)
    const { width, height } = this.dataset.desktopAgentFace !== undefined ? pill : 'desktopAgentIcon' in this.dataset ? { width: icon, height: icon } : { width: 0, height: 0 }
    return new DOMRect(0, 0, width, height)
  })
})
afterEach(() => {
  vi.unstubAllGlobals()
  endDesktopAgentPageCase()
  document.documentElement.style.removeProperty('--da-orb-zoom')
  delete (document as { elementFromPoint?: unknown }).elementFromPoint
})

describe('desktop agent panel: the icon\'s size', () => {
  it.each([36, 180, 224])('draws the size the app keeps, %i, and tells the window only that one', async size => {
    await shown(size)
    expect(drawn()).toBe(size)
    expect(grip()).toHaveAttribute('aria-valuenow', String(size))
  })

  it('tells no other size first', async () => {
    keeps(180)
    mount(state('idle'))
    await ready()
    await settle()
    expect(new Set(told().map(size => size.icon))).toEqual(new Set([180]))
    expect(bridge.keepIconSize).not.toHaveBeenCalled()
  })

  it.each([['an app that keeps none', undefined], ['a window that is not the panel', null]])('has the usual size and no grip on %s', async (_what, iconSize) => {
    if (iconSize === null) Object.assign(bridge, { iconSize: () => iconSize })
    mount(state('idle'))
    await ready()
    await waitFor(() => expect(told().at(-1)).toEqual(natural(USUAL)))
    expect(document.documentElement.style.getPropertyValue('--da-orb-zoom')).toBe('')
    expect(screen.queryByRole('slider')).toBeNull()
  })

  it('has a slider after the icon in the order of Tab, not inside its button', async () => {
    await shown()
    const orb = screen.getByTestId('desktop-agent-orb')
    expect(orb).not.toContainElement(grip())
    expect(orb.compareDocumentPosition(grip()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.getByTestId('desktop-agent-surface').compareDocumentPosition(grip()) & Node.DOCUMENT_POSITION_PRECEDING).toBeTruthy()
    expect(grip()).toHaveAttribute('tabindex', '0')
    expect(grip()).toHaveAttribute('aria-valuemin', '36')
    expect(grip()).toHaveAttribute('aria-valuemax', '224')
    expect(grip()).toHaveAttribute('title', i18nT('desktopAgent.icon_size'))
    expect(grip()).toHaveTextContent('')
  })

  it('follows a drag of the grip, in a window that has the room of the largest icon until it ends', async () => {
    await shown()
    await drag(60)
    // The grip is on the icon's round: 60 right and 60 down is an icon 99.4 wider.
    expect(drawn()).toBe(212)
    expect(grip()).toHaveAttribute('aria-valuenow', '212')
    move(-20)
    expect(drawn()).toBe(78)
    move(24)
    expect(drawn()).toBe(152)
    await settle()
    expect(told().every(size => JSON.stringify(size) === JSON.stringify(ROOM))).toBe(true)
    expect(bridge.keepIconSize).not.toHaveBeenCalled()
    up(24)
    await settle()
    expect(drawn()).toBe(152)
    expect(told().at(-1)).toEqual(natural(152))
    expect(bridge.keepIconSize.mock.calls).toEqual([[152]])
    // Nothing is held any more.
    move(60)
    expect(drawn()).toBe(152)
  })

  it('draws no step before the window has the room', async () => {
    await shown()
    let take = (_taken: boolean) => {}
    bridge.setPanelSize.mockImplementation(() => new Promise<boolean>(resolve => { take = resolve }))
    await drag(40)
    expect(told()).toEqual([ROOM])
    expect(drawn()).toBe(USUAL)
    await act(async () => { take(true) })
    expect(drawn()).toBe(178)
  })

  it('has the size the app keeps now when the page is drawn again in the same document', async () => {
    keeps(USUAL)
    const { unmount } = mount(state('idle'))
    await ready()
    await settle()
    await drag(40)
    up(40)
    await settle()
    unmount()
    mount(state('idle'))
    await ready()
    expect(drawn()).toBe(178)
    expect(grip()).toHaveAttribute('aria-valuenow', '178')
  })

  it('stays between 36 and 224', async () => {
    await shown()
    await drag(500)
    expect(drawn()).toBe(224)
    move(-500)
    expect(drawn()).toBe(36)
    up(-500)
    expect(bridge.keepIconSize.mock.calls).toEqual([[36]])
  })

  it('is no larger than the display holds, which keeps the size the person chose for a larger one', async () => {
    onDisplay(1512, 180)
    keeps(224)
    mount(state('idle'))
    await ready()
    await settle()
    expect(drawn()).toBe(164)
    // What End gives is the most the slider says it can be.
    expect(grip()).toHaveAttribute('aria-valuemax', '164')
    await drag(500)
    expect(drawn()).toBe(164)
    up(500)
    await settle()
    expect(bridge.keepIconSize).not.toHaveBeenCalled()
    onDisplay(1512, 900)
    act(() => { panelShown() })
    await settle()
    expect(drawn()).toBe(224)
    expect(grip()).toHaveAttribute('aria-valuemax', '224')
    expect(told().at(-1)).toEqual(natural(224))
  })

  it.each([
    ['a display that is narrow for the page\'s zoom', 384, 384, 192],
    ['one with a Dock at its right', 396, 428, 172],
    ['one that leaves it none, but at the usual size', 300, 300, USUAL],
  ])('grows no larger than leaves Stop its place beside the icon on %s', async (_what, free, width, most) => {
    onDisplay(free, 280, width)
    await shown()
    expect(grip()).toHaveAttribute('aria-valuemax', String(most))
    await drag(500)
    expect(drawn()).toBe(most)
  })

  const ENDS: [string, () => void][] = [
    ['the pointer is lost', () => { fireEvent.pointerCancel(window, at(0, 0, 0)) }],
    ['its capture is lost', () => { fireEvent(grip(), new Event('lostpointercapture', { bubbles: true })) }],
    ['its end was not heard', () => { fireEvent.pointerMove(window, at(900, 200, 0)) }],
    ['the panel hides', () => { act(() => { panelHidden() }) }],
    ['a display changes', () => { act(() => { panelShown() }) }],
  ]
  it.each(ENDS)('gives the room back and keeps the size when %s', async (_what, end) => {
    await shown()
    await drag(40)
    end()
    await settle()
    expect(told().at(-1)).toEqual(natural(178))
    expect(bridge.keepIconSize.mock.calls).toEqual([[178]])
    move(60)
    await settle()
    expect(drawn()).toBe(178)
  })

  it('Escape gives the size from before back, and is none of the panel\'s', async () => {
    await shown(180)
    await drag(-40)
    expect(drawn()).toBe(114)
    escape()
    await settle()
    expect(drawn()).toBe(180)
    expect(told().at(-1)).toEqual(natural(180))
    up(-40)
    expect(bridge.keepIconSize).not.toHaveBeenCalled()
    expect(bridge.hidePanel).not.toHaveBeenCalled()
  })

  it.each<[string, () => void, () => Promise<void>]>([
    ['the pointer', () => fireEvent.pointerMove(document.body, { ...at(310, 18, 0), pointerType: 'mouse' }), async () => { await drag(-60); up(-60) }],
    ['the focus of a key', () => screen.getByTestId('desktop-agent-hide').focus(), async () => { grip().focus(); fireEvent.keyDown(grip(), { key: 'Home' }); fireEvent.keyUp(grip(), { key: 'Home' }) }],
  ])('centers the pill on the new size, also after %s was on the button that hides the panel', async (_what, visit, change) => {
    await shown(224)
    const beside = screen.getByTestId('desktop-agent-surface').parentElement!
    act(visit)
    // The button keeps its place while its line can come.
    expect(beside).toHaveStyle({ alignItems: 'flex-start' })
    await act(change)
    await settle()
    expect(drawn()).toBeLessThan(224)
    expect(beside.style.alignItems).toBe('')
    expect(beside.style.paddingTop).toBe('')
  })

  it('a double press gives the usual size back, and a single one changes nothing', async () => {
    await shown(200)
    vi.spyOn(Date, 'now').mockReturnValue(1_000)
    down()
    move(1)
    up(1)
    await settle()
    expect(told()).toEqual([])
    expect(bridge.keepIconSize).not.toHaveBeenCalled()
    down()
    up(0)
    await settle()
    expect(drawn()).toBe(USUAL)
    expect(told().at(-1)).toEqual(natural(USUAL))
    expect(bridge.keepIconSize.mock.calls).toEqual([[USUAL]])
  })

  it('two presses far apart are no double press', async () => {
    await shown(200)
    vi.spyOn(Date, 'now').mockReturnValueOnce(1_000).mockReturnValueOnce(1_600)
    for (let i = 0; i < 2; i += 1) { down(); up(0) }
    await settle()
    expect(drawn()).toBe(200)
  })

  it('takes the arrow keys, Home and End, and keeps the size once the key is up', async () => {
    await shown()
    const key = async (name: string, wait = true) => {
      fireEvent.keyDown(grip(), { key: name })
      if (wait) await settle()
    }
    for (const [name, size] of [['ArrowUp', 120], ['ArrowRight', 128], ['ArrowDown', 120], ['ArrowLeft', 112], ['Home', 36], ['ArrowDown', 36], ['End', 224], ['ArrowUp', 224], ['ArrowLeft', 216]] as const) {
      await key(name)
      expect(drawn()).toBe(size)
    }
    expect(told().every(size => JSON.stringify(size) === JSON.stringify(ROOM))).toBe(true)
    expect(bridge.keepIconSize).not.toHaveBeenCalled()
    fireEvent.keyUp(grip(), { key: 'ArrowLeft' })
    await settle()
    expect(bridge.keepIconSize.mock.calls).toEqual([[216]])
    expect(told().at(-1)).toEqual(natural(216))
    // Up before the window answered: the size is the same.
    await key('ArrowDown', false)
    fireEvent.blur(grip())
    await settle()
    expect(drawn()).toBe(208)
    fireEvent.keyDown(grip(), { key: 'ArrowUp', metaKey: true })
    fireEvent.keyDown(grip(), { key: 'Enter' })
    await settle()
    expect(drawn()).toBe(208)
    expect(told().at(-1)).toEqual(natural(208))
  })
})

describe('desktop agent panel: a press on the grip is none on the icon', () => {
  const listening = async () => { act(() => fx.setRecording!(true)); await waitFor(() => expect(screen.getByTestId('desktop-agent-orb')).toHaveAccessibleDescription(i18nT('desktopAgent.panel.status_listening'))) }

  it.each([
    ['at rest', 'idle', 'orb', async () => {}],
    ['while it listens', 'idle', 'orb', listening],
    ['while a run works', 'running', 'mark', async () => {}],
  ] as const)('%s: neither a click nor a drag opens anything, listens or stops', async (_what, run, view, prepare) => {
    fx.attends = false
    pill = { width: 1, height: 44 }
    keeps(USUAL)
    mount(state(run), run === 'running' ? runningStore() : undefined)
    await ready()
    await prepare()
    await viewIs(view)
    fx.startVoice.mockClear()
    down()
    up(0)
    await settle()
    expect(panel()).toHaveAttribute('data-view', view)
    await drag(30)
    up(30)
    await settle()
    expect(panel()).toHaveAttribute('data-view', view)
    expect(fx.startVoice).not.toHaveBeenCalled()
    expect(fx.stopVoice).not.toHaveBeenCalled()
    expect(fx.cancelVoice).not.toHaveBeenCalled()
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    expect(bridge.hidePanel).not.toHaveBeenCalled()
    expect(bridge.keepIconSize).toHaveBeenCalledOnce()
    // The icon's own press is what it was.
    fireEvent.click(screen.getByTestId('desktop-agent-orb'))
    await viewIs(run === 'running' ? 'island' : 'pill')
  })

  it('answers no card', async () => {
    fx.approval = { pendingApproval: { slot: SLOT, title: 'Click Delete' }, approvalKey: 'k1' }
    await shown(USUAL, 'running', runningStore())
    down()
    up(0)
    await drag(30)
    up(30)
    expect(fx.handleApprovalAction).not.toHaveBeenCalled()
  })

  it('takes no focus', async () => {
    await shown()
    expect(fireEvent.mouseDown(grip())).toBe(false)
    fireEvent.mouseUp(grip())
  })

  it('the first press on a panel without the keys drags too, and the keys it brought go back as it ends', async () => {
    fx.attends = false
    pill = { width: 1, height: 44 }
    keeps(USUAL)
    mount(state('idle'))
    await ready()
    await viewIs('orb')
    await settle()
    document.elementFromPoint = vi.fn(() => grip())
    // The window's left edge is at 710: the press is at 800, 100 on the screen.
    vi.stubGlobal('screenX', 710)
    vi.stubGlobal('screenY', 10)
    act(() => firstClick({ down: true, x: 90, y: 90 }))
    // The first move there is counts from the press on.
    move(40)
    await settle()
    expect(drawn()).toBe(178)
    fireEvent.pointerUp(window, at(840, 140, 0))
    act(() => firstClick({ down: false, x: 130, y: 130 }))
    await settle()
    expect(bridge.keepIconSize.mock.calls).toEqual([[178]])
    expect(bridge.giveKeys).toHaveBeenCalledOnce()
    expect(bridge.pressAgain).not.toHaveBeenCalled()
    expect(panel()).toHaveAttribute('data-view', 'orb')
  })

  // The keys were not elsewhere, so the app would send a first click on anything else again.
  it.each([['the icon', false], ['a card', true]])('the first press on it starts a drag and is no click on %s', async (_what, card) => {
    fx.attends = false
    keeps(USUAL)
    pressed = 40
    vi.spyOn(api, 'desktopAgentPresses').mockImplementation(async () => pressed)
    const { store } = mount(state('running'), runningStore())
    await viewIs('mark')
    await waitFor(() => expect(bridge.giveKeys).toHaveBeenCalled())
    if (card) {
      act(() => { store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'permission', content: 'Click in Notes', cls: 'msg msg-p', meta: { approval_id: 'ap-1', tool_call_id: 'call-1' } } })) })
      fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
      await screen.findByTestId('desktop-agent-approval')
    }
    await settle()
    pressed += 1
    document.elementFromPoint = vi.fn(() => grip())
    vi.stubGlobal('screenX', 710)
    vi.stubGlobal('screenY', 10)
    await act(async () => { firstClick({ down: true, x: 90, y: 90 }) })
    move(40)
    await settle()
    expect(drawn()).toBeGreaterThan(USUAL)
    fireEvent.pointerUp(window, at(840, 140, 0))
    await act(async () => { firstClick({ down: false, x: 130, y: 130 }) })
    await settle()
    expect(bridge.keepIconSize).toHaveBeenCalledOnce()
    expect(bridge.pressAgain).not.toHaveBeenCalled()
    if (card) expect(screen.getByTestId('desktop-agent-approval')).toBeInTheDocument()
    else expect(panel()).toHaveAttribute('data-view', 'mark')
  })

  it.each<[string, () => void, number, boolean]>([
    ['a drag', () => {}, 1, true],
    ['a drag that Escape ended', () => { pressed += 1; escape() }, 1, true],
    ['a drag and a press elsewhere', () => {}, 2, false],
  ])('during a run, the click on Stop after %s of a first press is a click as any other: %#', async (_what, ends, presses, clicks) => {
    pressed = 40
    vi.spyOn(api, 'desktopAgentPresses').mockImplementation(async () => pressed)
    await shown(USUAL, 'running', runningStore())
    bridge.giveKeys.mockClear()
    windowKeys.here = true
    document.elementFromPoint = vi.fn(() => grip())
    vi.stubGlobal('screenX', 710)
    vi.stubGlobal('screenY', 10)
    await act(async () => firstClick({ down: true, x: 90, y: 90 }))
    move(40)
    await settle()
    act(ends)
    fireEvent.pointerUp(window, at(840, 140, 0))
    act(() => firstClick({ down: false, x: 130, y: 130 }))
    await settle()
    expect(bridge.giveKeys).toHaveBeenCalledOnce()
    pressed += presses
    const stop = screen.getByTestId('desktop-agent-stop')
    document.elementFromPoint = vi.fn(() => stop)
    await act(async () => { firstClick({ down: true, x: 200, y: 50 }); firstClick({ down: false, x: 200, y: 50 }) })
    expect(bridge.pressAgain).toHaveBeenCalledTimes(clicks ? 1 : 0)
  })

  it('a double press by two first presses gives the usual size back', async () => {
    await shown(200)
    vi.spyOn(Date, 'now').mockReturnValue(1_000)
    document.elementFromPoint = vi.fn(() => grip())
    for (let i = 0; i < 2; i += 1) act(() => { firstClick({ down: true, x: 90, y: 90 }); firstClick({ down: false, x: 90, y: 90 }) })
    await settle()
    expect(drawn()).toBe(USUAL)
    expect(bridge.keepIconSize.mock.calls).toEqual([[USUAL]])
  })

  it('a first press of another button gives the keys back and is no half of a double press', async () => {
    await shown(200)
    vi.spyOn(Date, 'now').mockReturnValue(1_000)
    document.elementFromPoint = vi.fn(() => grip())
    act(() => firstClick({ down: true, x: 90, y: 90 }))
    fireEvent.pointerMove(window, at(803, 100, 2))
    fireEvent.pointerUp(window, { ...at(803, 100, 0), button: 2 })
    expect(bridge.giveKeys).toHaveBeenCalledOnce()
    // The same, let go where it was pressed.
    act(() => firstClick({ down: true, x: 90, y: 90 }))
    fireEvent.pointerUp(window, { ...at(800, 100, 0), button: 2 })
    expect(bridge.giveKeys).toHaveBeenCalledTimes(2)
    down()
    up(0)
    await settle()
    expect(drawn()).toBe(200)
    expect(bridge.keepIconSize).not.toHaveBeenCalled()
  })

  it('a first press on the icon itself is the icon\'s', async () => {
    fx.attends = false
    keeps(USUAL)
    mount(state('idle'))
    await ready()
    await viewIs('orb')
    const orb = screen.getByTestId('desktop-agent-orb')
    document.elementFromPoint = vi.fn(() => orb)
    await act(async () => { firstClick({ down: true, x: 50, y: 50 }) })
    move(0)
    move(40)
    await act(async () => { firstClick({ down: false, x: 90, y: 90 }) })
    await viewIs('pill')
    expect(bridge.keepIconSize).not.toHaveBeenCalled()
  })

  it('leaves the keys where they are after a press that did not bring them', async () => {
    await shown()
    await drag(40)
    up(40)
    await settle()
    expect(bridge.giveKeys).not.toHaveBeenCalled()
  })
})
