/**
 * The arm's time (`usePressArm`) on its own: a window that moved with no
 * resize starts it over, Strict Mode, which runs every effect of a new card
 * twice, leaves it running, and a control that moves, appears, comes into view
 * or changes its words inside a card that keeps its box starts it over. What a
 * browser lays out and scrolls is the harness's
 * (`scripts/lib/desktop-agent-arm-scenes.mjs`). The cards' own cases are
 * `DesktopAgentApproval.test.tsx`'s and `PendingQuestionCard.compact.test.tsx`'s.
 */
import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ARM_MS, COMMITS, type PressArm, usePressArm } from '../components/pressArm'

let arm: PressArm | null = null

function Card({ turn }: { turn?: number }) {
  arm = usePressArm(turn)
  return <div ref={arm.ref} />
}

const press = () => {
  let took = true
  act(() => { took = arm?.ready() ?? true })
  return took
}

describe.each([['alone', false], ['under Strict Mode', true]])('usePressArm, %s', (_name, reactStrictMode) => {
  beforeEach(() => {
    vi.useFakeTimers()
    arm = null
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('takes a press once its time ran out on a card that stays in place, and shows it', () => {
    render(<Card />, { reactStrictMode })
    act(() => { vi.advanceTimersByTime(ARM_MS - 1) })
    expect(press()).toBe(false)
    act(() => { vi.advanceTimersByTime(1) })
    expect(press()).toBe(true)
    expect(arm?.armed).toBe(true)
  })

  it('starts its time over when the window moved with no resize, so the press does not commit', () => {
    render(<Card />, { reactStrictMode })
    act(() => { vi.advanceTimersByTime(ARM_MS) })
    expect(press()).toBe(true)
    // The window lands on another display at the same size: no resize event.
    vi.spyOn(window, 'screenX', 'get').mockReturnValue(1920)
    expect(press()).toBe(false)
    act(() => { vi.advanceTimersByTime(ARM_MS) })
    expect(press()).toBe(true)
  })

  it('a window that moved while its time ran, with no word of it, starts it over, so the first press after it counts', () => {
    render(<Card />, { reactStrictMode })
    act(() => { vi.advanceTimersByTime(ARM_MS / 2) })
    vi.spyOn(window, 'screenX', 'get').mockReturnValue(1920)
    act(() => { vi.advanceTimersByTime(ARM_MS / 2) })
    expect(arm?.armed).toBe(false)
    act(() => { vi.advanceTimersByTime(ARM_MS) })
    expect(arm?.armed).toBe(true)
    expect(press()).toBe(true)
  })

  it('starts its time over as a page turns, and takes a press after it', () => {
    const view = render(<Card turn={0} />, { reactStrictMode })
    act(() => { vi.advanceTimersByTime(ARM_MS) })
    view.rerender(<Card turn={1} />)
    expect(press()).toBe(false)
    act(() => { vi.advanceTimersByTime(ARM_MS) })
    expect(press()).toBe(true)
  })
})

describe('usePressArm: a control inside a card that keeps its box', () => {
  const act1 = vi.fn()
  /** Each element's box, by test id: a card at its height cap, and what is in it. */
  let boxes: Record<string, [number, number, number, number]>
  function Capped({ scope = false, words = 'Allow' }: { scope?: boolean; words?: string }) {
    arm = usePressArm()
    return (
      <div data-testid="face">
        <div ref={arm.ref} data-testid="card">
          <div data-testid="body" style={{ overflowY: 'auto' }}>
            <button type="button" data-testid="allow" {...COMMITS} onClick={arm.press(act1)}>{words}</button>
            {scope && <button type="button" data-testid="scope" {...COMMITS} onClick={arm.press(act1)}>For the session</button>}
          </div>
        </div>
      </div>
    )
  }
  const after = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })
  const click = (id: string, detail = 1) => {
    fireEvent.mouseDown(screen.getByTestId(id), { detail })
    fireEvent.mouseUp(screen.getByTestId(id), { detail })
    fireEvent.click(screen.getByTestId(id), { detail })
  }

  beforeEach(() => {
    vi.useFakeTimers()
    boxes = { face: [0, 0, 340, 360], card: [0, 0, 340, 360], body: [0, 36, 340, 360], allow: [200, 300, 300, 328], scope: [72, 330, 330, 350] }
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      const [left, top, right, bottom] = boxes[this.dataset.testid ?? ''] ?? [0, 0, 0, 0]
      return { left, top, right, bottom, x: left, y: top, width: right - left, height: bottom - top, toJSON: () => ({}) } as DOMRect
    })
    // As laid out, each is at its box's place in the page.
    const laid = { offsetLeft: ([l]: number[]) => l, offsetTop: ([, t]: number[]) => t, offsetWidth: ([l, , r]: number[]) => r - l, offsetHeight: ([, t, , b]: number[]) => b - t }
    for (const [name, of] of Object.entries(laid)) {
      vi.spyOn(HTMLElement.prototype, name as 'offsetLeft', 'get').mockImplementation(function (this: HTMLElement) { return of(boxes[this.dataset.testid ?? ''] ?? [0, 0, 0, 0]) })
    }
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    act1.mockReset()
  })

  const changes: [string, (view: ReturnType<typeof render>) => void, string][] = [
    ['another control appears', view => { view.rerender(<Capped scope />) }, 'scope'],
    ['it scrolls', () => { boxes.allow = [200, 200, 300, 228]; fireEvent.scroll(screen.getByTestId('body')) }, 'allow'],
    ['it moves and nothing says so', () => { boxes.allow = [200, 200, 300, 228] }, 'allow'],
    ['half a pixel less of it shows', () => { boxes.body = [0, 36, 340, 327.5]; fireEvent.scroll(screen.getByTestId('body')) }, 'allow'],
    ['its words change', view => { view.rerender(<Capped words="Allow for this session" />) }, 'allow'],
  ]
  it.each(changes)('%s: a press within ARM_MS does nothing, and one after it commits', (_what, change, id) => {
    const view = render(<Capped />)
    after(ARM_MS)
    expect(arm?.armed).toBe(true)
    act(() => { change(view) })
    click(id)
    expect(act1).not.toHaveBeenCalled()
    after(ARM_MS - 1)
    click(id)
    expect(act1).not.toHaveBeenCalled()
    after(1)
    click(id)
    expect(act1).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['its lower edge is cut off', [0, 36, 340, 310]],
    ['its upper edge is cut off', [0, 320, 340, 360]],
    ['its side is cut off', [0, 36, 280, 360]],
  ] as [string, [number, number, number, number]][])('a control of which only a part shows takes no press, however long, and comes into view: %s', (_how, body) => {
    render(<Capped />)
    const allow = screen.getByTestId('allow')
    allow.scrollIntoView = vi.fn()
    boxes.body = body
    act(() => { fireEvent.scroll(screen.getByTestId('body')) })
    after(ARM_MS * 3)
    click('allow')
    act(() => { fireEvent.click(allow, { detail: 0 }) })
    expect(act1).not.toHaveBeenCalled()
    expect(allow.scrollIntoView).toHaveBeenCalledWith({ block: 'nearest' })
    boxes.body = [0, 36, 340, 360]
    act(() => { fireEvent.scroll(screen.getByTestId('body')) })
    after(ARM_MS)
    click('allow')
    expect(act1).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['what a held button shrinks by counts as shown', 325.7, 1],
    ['more than that does not', 324.5, 0],
  ])('a tall control scrolled into view while it was held: %s', (_how, bottom, times) => {
    boxes.allow = [200, 228, 300, 328]
    boxes.body = [0, 36, 340, bottom]
    render(<Capped />)
    after(ARM_MS)
    click('allow')
    expect(act1).toHaveBeenCalledTimes(times)
  })

  it('a press begun on a control of which a part showed is refused, however long it is held after all of it came into view', () => {
    boxes.body = [0, 36, 340, 310]
    render(<Capped />)
    after(ARM_MS)
    fireEvent.pointerDown(screen.getByTestId('allow'))
    boxes.body = [0, 36, 340, 360]
    act(() => { fireEvent.scroll(screen.getByTestId('body')) })
    after(ARM_MS * 2)
    click('allow')
    expect(act1).not.toHaveBeenCalled()
    fireEvent.pointerDown(screen.getByTestId('allow'))
    click('allow')
    expect(act1).toHaveBeenCalledTimes(1)
  })

  it('a Space held from while only a part showed is refused as it comes up, and one after it is not', () => {
    boxes.body = [0, 36, 340, 310]
    render(<Capped />)
    const allow = screen.getByTestId('allow')
    // As a browser does: the key's release is the button's click. A release called off
    // would leave the button its pressed look.
    const up = () => {
      expect(fireEvent.keyUp(allow, { key: ' ' })).toBe(true)
      fireEvent.click(allow, { detail: 0 })
      after(0)
    }
    after(ARM_MS)
    fireEvent.keyDown(allow, { key: ' ' })
    boxes.body = [0, 36, 340, 360]
    act(() => { fireEvent.scroll(screen.getByTestId('body')) })
    after(ARM_MS)
    fireEvent.keyDown(allow, { key: ' ', repeat: true })
    after(ARM_MS)
    up()
    expect(act1).not.toHaveBeenCalled()
    fireEvent.click(allow, { detail: 0 })
    expect(act1).toHaveBeenCalledTimes(1)
    fireEvent.keyDown(allow, { key: ' ' })
    up()
    expect(act1).toHaveBeenCalledTimes(2)
  })

  it('a control taller than its room takes a press once it fills that room', () => {
    boxes.body = [0, 36, 340, 84]
    boxes.allow = [72, 60, 330, 124]
    render(<Capped />)
    after(ARM_MS)
    click('allow')
    expect(act1).not.toHaveBeenCalled()
    boxes.allow = [72, 30, 330, 94]
    act(() => { fireEvent.scroll(screen.getByTestId('body')) })
    after(ARM_MS)
    click('allow')
    expect(act1).toHaveBeenCalledTimes(1)
  })

  it('the second click of a double-click never commits, however slow: not on what the first brought, nor twice, nor after a refused first', () => {
    const view = render(<Capped />)
    after(ARM_MS)
    fireEvent.mouseDown(document.body, { detail: 1 })
    fireEvent.mouseUp(document.body, { detail: 1 })
    view.rerender(<Capped scope />)
    after(ARM_MS * 3)
    click('scope', 2)
    expect(act1).not.toHaveBeenCalled()
    // A longer run that began elsewhere is refused to its end.
    click('scope', 3)
    expect(act1).not.toHaveBeenCalled()
    click('allow', 1)
    expect(act1).toHaveBeenCalledTimes(1)
    click('allow', 2)
    click('allow', 3)
    expect(act1).toHaveBeenCalledTimes(1)
  })

  it('a press that goes down while the time runs commits nothing, however late it comes up; the next one does', () => {
    render(<Capped />)
    const allow = screen.getByTestId('allow')
    fireEvent.pointerDown(allow)
    act(() => { vi.advanceTimersByTime(ARM_MS) })
    // As a touch does: its mousedown comes only as it comes up.
    fireEvent.mouseDown(allow, { detail: 1 })
    fireEvent.mouseUp(allow, { detail: 1 })
    fireEvent.click(allow, { detail: 1 })
    expect(act1).not.toHaveBeenCalled()
    fireEvent.pointerDown(allow)
    click('allow', 1)
    expect(act1).toHaveBeenCalledTimes(1)
  })

  it('nor does a third press that goes down while the time runs', () => {
    render(<Capped />)
    const allow = screen.getByTestId('allow')
    fireEvent.pointerDown(allow)
    click('allow', 1)
    click('allow', 2)
    fireEvent.pointerDown(allow)
    act(() => { vi.advanceTimersByTime(ARM_MS) })
    click('allow', 3)
    expect(act1).not.toHaveBeenCalled()
  })

  it('nor does a Space that goes down while the time runs; one after it, and a click with no key before it, do', () => {
    render(<Capped />)
    const allow = screen.getByTestId('allow')
    // Called off as it goes down, so the browser presses nothing as it comes up.
    expect(fireEvent.keyDown(allow, { key: ' ' })).toBe(false)
    act(() => { vi.advanceTimersByTime(ARM_MS) })
    expect(fireEvent.keyDown(allow, { key: ' ' })).toBe(true)
    fireEvent.click(allow, { detail: 0 })
    expect(act1).toHaveBeenCalledTimes(1)
  })

  it('while the surface around it moves to a new size the time waits, and starts whole as it ends', async () => {
    const at = (moving: boolean) => <div data-morphing={String(moving)}><Capped /></div>
    const view = render(at(true))
    act(() => { vi.advanceTimersByTime(ARM_MS * 3) })
    click('allow', 1)
    expect(act1).not.toHaveBeenCalled()
    expect(arm!.held).toBe(true)
    view.rerender(at(false))
    await act(async () => {})
    expect(arm!.held).toBe(false)
    act(() => { vi.advanceTimersByTime(ARM_MS - 1) })
    click('allow', 1)
    expect(act1).not.toHaveBeenCalled()
    act(() => { vi.advanceTimersByTime(1) })
    click('allow', 1)
    expect(act1).toHaveBeenCalledTimes(1)
  })

  it('an answer beside them takes every click but the rest of a double-click that began on one of them', () => {
    const deny = vi.fn()
    render(<Capped />)
    const clicked = (detail: number) => act(() => { arm!.beside(deny)({ detail } as never) })
    // The rest of a double-click that began before the card came.
    clicked(2)
    expect(deny).not.toHaveBeenCalled()
    fireEvent.mouseDown(document.body, { detail: 1 })
    fireEvent.mouseUp(document.body, { detail: 1 })
    // At once, twice over, and by a key.
    clicked(1)
    clicked(2)
    clicked(0)
    expect(deny).toHaveBeenCalledTimes(3)
    // Allow's first click, whose failure brought Deny under the pointer.
    click('allow', 1)
    clicked(2)
    clicked(3)
    expect(deny).toHaveBeenCalledTimes(3)
    fireEvent.mouseDown(document.body, { detail: 1 })
    fireEvent.mouseUp(document.body, { detail: 1 })
    clicked(1)
    expect(deny).toHaveBeenCalledTimes(4)
  })

  it('a person who goes on clicking one control that turned the first clicks away gets through', () => {
    render(<Capped />)
    click('allow', 1)
    after(ARM_MS)
    click('allow', 2)
    expect(act1).not.toHaveBeenCalled()
    click('allow', 3)
    expect(act1).toHaveBeenCalledTimes(1)
  })
})
