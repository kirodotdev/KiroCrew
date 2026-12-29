import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { useRef } from 'react'
import { OPEN_MESSAGE_TYPE } from './useFrameOpenLink'
import {
  checkEntry, FOCUS_ENTRY_CHECK_MS, focusEntry, frameInputs, hostInput, INPUT_MESSAGE_TYPE, tiedToFrame, useFrameLinkBridge, webUrlOf,
} from './useFrameLinkBridge'
import { FrameLinkChip } from '../components/FrameLinkChip'
import { LocalOverlayRoot } from '../components/overlayRoot'
import { setInternalNavHandler } from '../utils/internalNav'

const URL_A = 'https://github.com/example-org/repo/pull/7'

/** A host with one frame. The frame's window is a unique object: the hook compares identity only. */
function Host({ frame, open, gesture, tied, claim }: {
  frame: HTMLIFrameElement
  open: (url: string) => void
  gesture?: (frame: HTMLIFrameElement) => boolean
  tied?: (frame: HTMLIFrameElement) => boolean
  claim?: (url: string) => boolean
}) {
  const ref = useRef<HTMLIFrameElement | null>(frame)
  return <>{useFrameLinkBridge([ref], open, gesture ?? (() => true), tied ?? (() => true), undefined, undefined, claim)}</>
}

function fakeFrame(): HTMLIFrameElement {
  return { contentWindow: {} as Window, blur: vi.fn() } as unknown as HTMLIFrameElement
}

/** A real, focusable iframe in its own holder, with a unique window. */
/** The ring round the frame the button is for: [left, top, width, height]. */
function ringBox(): number[] {
  const { left, top, width, height } = document.querySelector<HTMLElement>('[data-frame-link-chip-ring]')!.style
  return [left, top, width, height].map((v) => Number.parseFloat(v))
}

function realFrame(): { holder: HTMLDivElement; frame: HTMLIFrameElement; win: Window } {
  const holder = document.createElement('div')
  holder.setAttribute('data-test-holder', '')
  const frame = document.createElement('iframe')
  frame.tabIndex = 0
  holder.appendChild(frame)
  document.body.appendChild(holder)
  const win = {} as Window
  Object.defineProperty(frame, 'contentWindow', { configurable: true, value: win })
  return { holder, frame, win }
}

/** Focus moving from the dashboard into *frame*: the dashboard's window blurs. */
function enter(frame: HTMLIFrameElement) {
  frame.focus()
  window.dispatchEvent(new FocusEvent('blur'))
}

function post(data: unknown, source: unknown) {
  const event = new MessageEvent('message', { data })
  Object.defineProperty(event, 'source', { value: source })
  act(() => { window.dispatchEvent(event) })
}

const focused = (f: HTMLIFrameElement) => document.activeElement === f

beforeEach(() => {
  // No dashboard input in the last activation lifespan unless a test says so.
  hostInput.lastAt = -Infinity
  frameInputs.clear()
  focusEntry.frame = null
  focusEntry.pointer = null
  focusEntry.pointerAt = -Infinity
  // Stops a watch an earlier test left running, so each test starts its own.
  checkEntry()
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  document.querySelectorAll('[data-test-holder]').forEach((n) => n.remove())
})

describe('useFrameLinkBridge', () => {
  it('opens nothing, and offers nothing, for a link its host refuses', () => {
    const frame = fakeFrame()
    const open = vi.fn()
    function Refusing() {
      const ref = useRef<HTMLIFrameElement | null>(frame)
      return <>{useFrameLinkBridge([ref], open, () => true, () => true, (url) => url === URL_A)}</>
    }
    render(<Refusing />)
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, frame.contentWindow)
    expect(open).not.toHaveBeenCalled()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('opens on a click tied to its frame, with no dialog', () => {
    const frame = fakeFrame()
    const open = vi.fn()
    render(<Host frame={frame} open={open} />)
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, frame.contentWindow)
    expect(open).toHaveBeenCalledTimes(1)
    expect(open).toHaveBeenCalledWith(URL_A)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('opens nothing, and offers nothing, without a click in that frame', () => {
    const frame = fakeFrame()
    const open = vi.fn()
    render(<Host frame={frame} open={open} gesture={() => false} tied={() => false} />)
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, frame.contentWindow)
    expect(open).not.toHaveBeenCalled()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('opens once per click: focus moves to the frame holder, so a page posting again opens nothing', () => {
    const { holder, frame, win } = realFrame()
    const open = vi.fn()
    render(<Host frame={frame} open={open} gesture={focused} />)
    frame.focus()
    expect(document.activeElement).toBe(frame)
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, win)
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, win)
    post({ type: OPEN_MESSAGE_TYPE, url: 'https://example.test/other' }, win)
    expect(open).toHaveBeenCalledTimes(1)
    // A keyboard user keeps their place: focus is on the frame's holder, one
    // Tab from the page, not dropped on the document body.
    expect(document.activeElement).toBe(holder)
    expect(holder.getAttribute('tabindex')).toBe('-1')
  })

  it('ignores a message from a window that is not its frame', () => {
    const frame = fakeFrame()
    const open = vi.fn()
    render(<Host frame={frame} open={open} />)
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, {} as Window)
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, window)
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, null)
    expect(open).not.toHaveBeenCalled()
  })

  it.each([
    'javascript:alert(1)',
    'data:text/html,<p>x</p>',
    'blob:https://example.test/0b1c',
    'file:///etc/hosts',
    'mailto:someone@example.test',
    'vscode://file/x',
    'https://user:pass@example.test/',
    'https://github.com@evil.example/',
  ])('refuses %s', (url) => {
    const frame = fakeFrame()
    const open = vi.fn()
    render(<Host frame={frame} open={open} />)
    post({ type: OPEN_MESSAGE_TYPE, url }, frame.contentWindow)
    expect(open).not.toHaveBeenCalled()
  })

  it('opens the parsed URL, so what the hover title shows is what opens', () => {
    expect(webUrlOf({ type: OPEN_MESSAGE_TYPE, url: 'HTTPS://Example.TEST/a b' })).toBe('https://example.test/a%20b')
    expect(webUrlOf({ type: OPEN_MESSAGE_TYPE, url: 'http://example.test' })).toBe('http://example.test/')
    expect(webUrlOf({ type: 'kirocrew-dashboard:act', url: URL_A })).toBeNull()
    // A path is a page of this dashboard.
    expect(webUrlOf({ type: OPEN_MESSAGE_TYPE, url: '/artifacts/weekly-report' }))
      .toBe(`${window.location.origin}/artifacts/weekly-report`)
    expect(webUrlOf({ type: OPEN_MESSAGE_TYPE, url: '/chat?sid=chat-1-2' }))
      .toBe(`${window.location.origin}/chat?sid=chat-1-2`)
    const long = `https://example.test/${'a'.repeat(4096)}`
    expect(webUrlOf({ type: OPEN_MESSAGE_TYPE, url: long })).toBe(long)
  })

  it('opens through window.open with noopener and noreferrer by default', () => {
    const frame = fakeFrame()
    const spy = vi.spyOn(window, 'open').mockImplementation(() => null)
    function DefaultHost() {
      const ref = useRef<HTMLIFrameElement | null>(frame)
      useFrameLinkBridge([ref], undefined, () => true, () => true)
      return null
    }
    render(<DefaultHost />)
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, frame.contentWindow)
    expect(spy).toHaveBeenCalledWith(URL_A, '_blank', 'noopener,noreferrer')
  })

  it('records the dashboard\'s own clicks and keys', () => {
    const now = vi.spyOn(performance, 'now').mockReturnValue(1234)
    document.body.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }))
    expect(hostInput.lastAt).toBe(1234)
    now.mockReturnValue(5678)
    document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true }))
    expect(hostInput.lastAt).toBe(5678)
  })

  it('records where focus came in from the dashboard, and the frame under the pointer', () => {
    const a = realFrame().frame
    const b = realFrame().frame
    enter(a)
    expect(focusEntry.frame).toBe(a)
    window.dispatchEvent(new FocusEvent('focus'))
    expect(focusEntry.frame).toBeNull()
    b.dispatchEvent(new MouseEvent('pointerover', { bubbles: true }))
    expect(focusEntry.pointer).toBe(b)
    document.body.dispatchEvent(new MouseEvent('pointerover', { bubbles: true }))
    expect(focusEntry.pointer).toBeNull()
  })
})

describe('tying the click to the asking frame', () => {
  /** The real tie and gesture test: the frame must hold focus. */
  function Real({ frame, open }: { frame: HTMLIFrameElement; open: (url: string) => void }) {
    const ref = useRef<HTMLIFrameElement | null>(frame)
    return <>{useFrameLinkBridge([ref], open, focused)}</>
  }

  const chip = () => screen.queryByRole('button', { name: /github\.com/ })

  it('opens at once on a click inside the frame', () => {
    const { frame, win } = realFrame()
    const open = vi.fn()
    render(<Real frame={frame} open={open} />)
    enter(frame)
    expect(tiedToFrame(frame)).toBe(true)
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, win)
    expect(open).toHaveBeenCalledWith(URL_A)
    expect(chip()).toBeNull()
  })

  it('shows the button instead of opening when the click was in another frame', () => {
    const other = realFrame().frame
    const { frame, win } = realFrame()
    const open = vi.fn()
    render(<Real frame={frame} open={open} />)
    // Focus came into the other frame from the dashboard, then moved to this one
    // from that frame, which fires nothing in the dashboard.
    enter(other)
    frame.focus()
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, win)
    expect(open).not.toHaveBeenCalled()
    const button = chip()
    expect(button).not.toBeNull()
    expect(button!.textContent).toBe('Open github.com')
    expect(button!.getAttribute('title')).toBe(URL_A)
    // It takes focus, so the frame cannot ask again on the same click.
    expect(document.activeElement).toBe(button)
  })

  it('opens when the person clicks the button, and the button goes', () => {
    const other = realFrame().frame
    const { holder, frame, win } = realFrame()
    const open = vi.fn()
    render(<Real frame={frame} open={open} />)
    enter(other)
    frame.focus()
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, win)
    fireEvent.click(chip()!)
    expect(open).toHaveBeenCalledTimes(1)
    expect(open).toHaveBeenCalledWith(URL_A)
    expect(chip()).toBeNull()
    expect(document.activeElement).toBe(holder)
  })

  it.each([
    ['a click or key in the dashboard is still live', () => { hostInput.lastAt = performance.now() }],
    ['a sibling frame reported a click', () => { post({ type: INPUT_MESSAGE_TYPE }, {} as Window) }],
    ['the pointer is over another frame', (other: HTMLIFrameElement) => {
      other.dispatchEvent(new MouseEvent('pointerover', { bubbles: true }))
    }],
  ])('shows the button when %s', (_label, arrange) => {
    const other = realFrame().frame
    const { frame, win } = realFrame()
    const open = vi.fn()
    render(<Real frame={frame} open={open} />)
    enter(frame)
    arrange(other)
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, win)
    expect(open).not.toHaveBeenCalled()
    expect(chip()).not.toBeNull()
  })

  describe('a dashboard page clicked just after a click in the dashboard', () => {
    let uninstall: (() => void) | null = null
    afterEach(() => { uninstall?.(); uninstall = null })

    /** A click in the dashboard (its tab, say), then the pointer onto the frame and a
     *  click there: the dashboard's click is still within an activation's lifespan. */
    function clickTabThenFrame(frame: HTMLIFrameElement) {
      hostInput.lastAt = performance.now()
      frame.dispatchEvent(new MouseEvent('pointerover', { bubbles: true }))
      // The entry came after the dashboard's click, by whatever the clock says.
      hostInput.lastAt = focusEntry.pointerAt - 1
      enter(frame)
    }

    it('opens in place on the first click', () => {
      const navigate = vi.fn()
      uninstall = setInternalNavHandler({ origins: [], open: navigate })
      const { frame, win } = realFrame()
      const open = vi.fn()
      render(<Real frame={frame} open={open} />)
      clickTabThenFrame(frame)
      post({ type: OPEN_MESSAGE_TYPE, url: '/schedule' }, win)
      expect(navigate).toHaveBeenCalledWith('/schedule')
      expect(open).not.toHaveBeenCalled()
      expect(screen.queryByRole('button', { name: /^Open / })).toBeNull()
    })

    it('still offers the button for a web URL, which opens a new tab', () => {
      uninstall = setInternalNavHandler({ origins: [], open: vi.fn() })
      const { frame, win } = realFrame()
      const open = vi.fn()
      render(<Real frame={frame} open={open} />)
      clickTabThenFrame(frame)
      post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, win)
      expect(open).not.toHaveBeenCalled()
      expect(chip()).not.toBeNull()
    })

    it('still offers the button for a new-tab request', () => {
      const navigate = vi.fn()
      uninstall = setInternalNavHandler({ origins: [], open: navigate })
      const { frame, win } = realFrame()
      const open = vi.fn()
      render(<LocalOverlayRoot><Real frame={frame} open={open} /></LocalOverlayRoot>)
      clickTabThenFrame(frame)
      post({ type: OPEN_MESSAGE_TYPE, url: '/schedule', tab: true }, win)
      expect(navigate).not.toHaveBeenCalled()
      expect(open).not.toHaveBeenCalled()
      expect(screen.queryByRole('button', { name: /^Open / })).not.toBeNull()
    })

    it('does not tie when the dashboard\'s key came after the pointer rested on the frame', () => {
      const navigate = vi.fn()
      uninstall = setInternalNavHandler({ origins: [], open: navigate })
      const { frame, win } = realFrame()
      render(<LocalOverlayRoot><Real frame={frame} open={vi.fn()} /></LocalOverlayRoot>)
      frame.dispatchEvent(new MouseEvent('pointerover', { bubbles: true }))
      // A key in the dashboard, then the page focuses itself: no click in the frame.
      hostInput.lastAt = focusEntry.pointerAt + 1
      enter(frame)
      post({ type: OPEN_MESSAGE_TYPE, url: '/schedule' }, win)
      expect(navigate).not.toHaveBeenCalled()
      expect(screen.queryByRole('button', { name: /^Open / })).not.toBeNull()
    })

    it('does not tie when the pointer is not over the frame', () => {
      const navigate = vi.fn()
      uninstall = setInternalNavHandler({ origins: [], open: navigate })
      const { frame, win } = realFrame()
      render(<LocalOverlayRoot><Real frame={frame} open={vi.fn()} /></LocalOverlayRoot>)
      hostInput.lastAt = performance.now()
      enter(frame)
      post({ type: OPEN_MESSAGE_TYPE, url: '/schedule' }, win)
      expect(navigate).not.toHaveBeenCalled()
      expect(screen.queryByRole('button', { name: /^Open / })).not.toBeNull()
    })

    it('does not tie when a sibling frame reported a click', () => {
      const navigate = vi.fn()
      uninstall = setInternalNavHandler({ origins: [], open: navigate })
      const { frame, win } = realFrame()
      render(<LocalOverlayRoot><Real frame={frame} open={vi.fn()} /></LocalOverlayRoot>)
      clickTabThenFrame(frame)
      post({ type: INPUT_MESSAGE_TYPE }, {} as Window)
      post({ type: OPEN_MESSAGE_TYPE, url: '/schedule' }, win)
      expect(navigate).not.toHaveBeenCalled()
      expect(screen.queryByRole('button', { name: /^Open / })).not.toBeNull()
    })

    it('opens nothing without a gesture in the frame', () => {
      const navigate = vi.fn()
      uninstall = setInternalNavHandler({ origins: [], open: navigate })
      const { frame, win } = realFrame()
      function NoGesture() {
        const ref = useRef<HTMLIFrameElement | null>(frame)
        return <>{useFrameLinkBridge([ref], vi.fn(), () => false)}</>
      }
      render(<NoGesture />)
      clickTabThenFrame(frame)
      post({ type: OPEN_MESSAGE_TYPE, url: '/schedule' }, win)
      expect(navigate).not.toHaveBeenCalled()
    })
  })

  it('does not count the frame\'s own reported input against it', () => {
    const { frame, win } = realFrame()
    const open = vi.fn()
    render(<Real frame={frame} open={open} />)
    enter(frame)
    post({ type: INPUT_MESSAGE_TYPE }, win)
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, win)
    expect(open).toHaveBeenCalledTimes(1)
  })

  it('forgets where focus came in once focus is seen in another frame, even if the frame takes it back', () => {
    // Focus came into this frame from the dashboard, then went to another frame (which
    // fires nothing in the dashboard), then this frame focused itself again.
    const other = realFrame().frame
    const { frame, win } = realFrame()
    const open = vi.fn()
    render(<Real frame={frame} open={open} />)
    enter(frame)
    other.focus()
    // The dashboard hears something while focus is elsewhere: here a pointer move.
    other.dispatchEvent(new MouseEvent('pointerover', { bubbles: true }))
    expect(focusEntry.frame).toBeNull()
    frame.focus()
    frame.dispatchEvent(new MouseEvent('pointerover', { bubbles: true }))
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, win)
    expect(open).not.toHaveBeenCalled()
    expect(chip()).not.toBeNull()
  })

  it('forgets where focus came in once the pointer reaches another frame, where it may click', () => {
    const other = realFrame().frame
    const { frame, win } = realFrame()
    const open = vi.fn()
    render(<Real frame={frame} open={open} />)
    enter(frame)
    // Focus never visibly leaves: a page that takes it straight back looks like this.
    other.dispatchEvent(new MouseEvent('pointerover', { bubbles: true }))
    expect(focusEntry.frame).toBeNull()
    frame.dispatchEvent(new MouseEvent('pointerover', { bubbles: true }))
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, win)
    expect(open).not.toHaveBeenCalled()
    expect(chip()).not.toBeNull()
  })

  it('also notices focus leaving the frame on its own timer', () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'setTimeout', 'clearTimeout'] })
    const other = realFrame().frame
    const { frame } = realFrame()
    enter(frame)
    other.focus()
    expect(focusEntry.frame).toBe(frame)
    act(() => { vi.advanceTimersByTime(FOCUS_ENTRY_CHECK_MS) })
    expect(focusEntry.frame).toBeNull()
  })

  it('takes the button away when its Crew is hidden behind a remote one', () => {
    const { frame } = realFrame()
    const onDismiss = vi.fn()
    const chipFor = (hidden: boolean) => (
      <LocalOverlayRoot hidden={hidden}>
        <FrameLinkChip url={URL_A} frame={frame} onOpen={vi.fn()} onDismiss={onDismiss} />
      </LocalOverlayRoot>
    )
    const { rerender } = render(chipFor(false))
    expect(onDismiss).not.toHaveBeenCalled()
    rerender(chipFor(true))
    expect(onDismiss).toHaveBeenCalled()
  })

  it('draws the button above a hover card frame and above a popover holding the frame', () => {
    const card = realFrame()
    Object.assign(card.frame.style, { position: 'fixed', zIndex: '2147482000' })
    const popover = realFrame()
    Object.assign(popover.holder.style, { position: 'fixed', zIndex: '2147482000' })
    for (const { frame } of [card, popover]) {
      const { unmount } = render(<FrameLinkChip url={URL_A} frame={frame} onOpen={vi.fn()} onDismiss={vi.fn()} />)
      expect(Number(chip()!.style.zIndex)).toBeGreaterThan(2147482000)
      unmount()
    }
  })

  it('keeps the button on the overlay layer, as before, for a frame in the page', () => {
    const { frame } = realFrame()
    render(<FrameLinkChip url={URL_A} frame={frame} onOpen={vi.fn()} onDismiss={vi.fn()} />)
    expect(chip()!.style.zIndex).toBe('10000')
  })

  it('keeps the button on the top layer when a frame claims the highest one', () => {
    const { frame } = realFrame()
    Object.assign(frame.style, { position: 'fixed', zIndex: '2147483647' })
    render(<FrameLinkChip url={URL_A} frame={frame} onOpen={vi.fn()} onDismiss={vi.fn()} />)
    expect(chip()!.style.zIndex).toBe('2147483647')
  })

  it('touches the frame outside its top or bottom edge, squared where it meets it, and sits inset inside only with no room on either side', () => {
    // [frame top, frame height] in a 1024 by 768 window; the frame spans x 600 to 900.
    const cases: Array<[number, number, { top?: number; bottom?: number; rightEdge: number }, string | null, number[]]> = [
      // Room above: the button's bottom edge is the frame's top edge.
      [200, 200, { bottom: 200, rightEdge: 900 }, 'rounded-b-none', [598, 198, 304, 204]],
      // Room only below: the button's top edge is the frame's bottom edge.
      [20, 200, { top: 220, rightEdge: 900 }, 'rounded-t-none', [598, 18, 304, 204]],
      // Room on neither side: inside the top right corner, 8 px in from each edge.
      [10, 750, { top: 18, rightEdge: 892 }, null, [598, 8, 304, 754]],
    ]
    for (const [top, height, want, joined, ring] of cases) {
      const { frame } = realFrame()
      frame.getBoundingClientRect = () => new DOMRect(600, top, 300, height)
      const { unmount } = render(<FrameLinkChip url={URL_A} frame={frame} onOpen={vi.fn()} onDismiss={vi.fn()} />)
      const style = chip()!.style
      const got = {
        ...(style.top ? { top: Number.parseFloat(style.top) } : {}),
        ...(style.bottom ? { bottom: window.innerHeight - Number.parseFloat(style.bottom) } : {}),
        rightEdge: window.innerWidth - Number.parseFloat(style.right),
      }
      expect(got).toEqual(want)
      const classes = [...chip()!.classList]
      expect(classes.filter((c) => /^rounded-[tb]-none$/.test(c))).toEqual(joined ? [joined] : [])
      expect(classes.some((c) => /^shadow-(?!none)/.test(c))).toBe(false)
      expect(classes.some((c) => /^focus-visible:outline-offset-\[-/.test(c))).toBe(true)
      // A 2 px ring just outside the frame, cut to the window, marks which frame it is for.
      expect(ringBox()).toEqual(ring)
      unmount()
    }
  })

  it('counts room, and sits inside, within the scrolling box that clips the frame, not the window', () => {
    // The holder clips at x 100 to 1000, y 60 to 700, like the page an artifact scrolls in.
    const cases: Array<[DOMRect, { top: number; rightEdge: number }, number[]]> = [
      // The frame runs past the holder on every side: inside the part that shows, 8 px in,
      // and the ring is cut to the holder.
      [new DOMRect(150, -400, 900, 2000), { top: 68, rightEdge: 992 }, [148, 60, 852, 640]],
      // 20 px above the frame are left in the holder, too few: under the frame instead.
      [new DOMRect(150, 80, 900, 200), { top: 280, rightEdge: 1000 }, [148, 78, 852, 204]],
    ]
    for (const [rect, want, ring] of cases) {
      const { holder, frame } = realFrame()
      holder.style.overflow = 'auto'
      holder.getBoundingClientRect = () => new DOMRect(100, 60, 900, 640)
      frame.getBoundingClientRect = () => rect
      const { unmount } = render(<FrameLinkChip url={URL_A} frame={frame} onOpen={vi.fn()} onDismiss={vi.fn()} />)
      const style = chip()!.style
      expect({ top: Number.parseFloat(style.top), rightEdge: window.innerWidth - Number.parseFloat(style.right) }).toEqual(want)
      expect(ringBox()).toEqual(ring)
      unmount()
      holder.remove()
    }
  })

  it('ignores a box that only hides its overflow, so a framed artifact keeps the button outside', () => {
    const { holder, frame } = realFrame()
    holder.style.overflow = 'hidden'
    holder.getBoundingClientRect = () => new DOMRect(600, 200, 300, 200)
    frame.getBoundingClientRect = () => new DOMRect(600, 200, 300, 200)
    render(<FrameLinkChip url={URL_A} frame={frame} onOpen={vi.fn()} onDismiss={vi.fn()} />)
    expect(window.innerHeight - Number.parseFloat(chip()!.style.bottom)).toBe(200)
    expect(ringBox()).toEqual([598, 198, 304, 204])
  })

  it('places the button again when its frame changes size', () => {
    let resized: (() => void) | null = null
    vi.stubGlobal('ResizeObserver', class {
      constructor(cb: () => void) { resized = cb }
      observe() {}
      disconnect() { resized = null }
    })
    const { frame } = realFrame()
    let rect = new DOMRect(600, 200, 300, 200)
    frame.getBoundingClientRect = () => rect
    const onDismiss = vi.fn()
    const { unmount } = render(<FrameLinkChip url={URL_A} frame={frame} onOpen={vi.fn()} onDismiss={onDismiss} />)
    expect(window.innerWidth - Number.parseFloat(chip()!.style.right)).toBe(900)
    // The card grows to the left and up: its top right corner moves.
    rect = new DOMRect(500, 150, 300, 250)
    act(() => { resized?.() })
    expect(window.innerWidth - Number.parseFloat(chip()!.style.right)).toBe(800)
    expect(window.innerHeight - Number.parseFloat(chip()!.style.bottom)).toBe(150)
    // A scroll elsewhere after the move leaves the frame where it now is: the button stays.
    act(() => { document.body.dispatchEvent(new Event('scroll')) })
    expect(onDismiss).not.toHaveBeenCalled()
    unmount()
    expect(resized).toBeNull()
    vi.unstubAllGlobals()
  })

  it('keeps the button however long it waits, and takes it away on a click elsewhere or Escape', () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const other = realFrame().frame
    const { holder, frame, win } = realFrame()
    const open = vi.fn()
    render(<Real frame={frame} open={open} />)
    const ask = () => {
      enter(other)
      frame.focus()
      post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, win)
      expect(chip()).not.toBeNull()
    }
    ask()
    // No timer: a slow reader still finds it a minute later.
    act(() => { vi.advanceTimersByTime(60_000) })
    expect(chip()).not.toBeNull()
    act(() => { document.body.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true })) })
    expect(chip()).toBeNull()
    ask()
    act(() => { document.body.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true })) })
    expect(chip()).toBeNull()
    ask()
    act(() => { fireEvent.keyDown(chip()!, { key: 'Escape' }) })
    expect(chip()).toBeNull()
    expect(document.activeElement).toBe(holder)
    expect(open).not.toHaveBeenCalled()
  })

  it('keeps the button while something beside the frame scrolls, and takes it away when the frame moves', () => {
    const other = realFrame().frame
    const { frame, win } = realFrame()
    let top = 100
    frame.getBoundingClientRect = () => new DOMRect(0, top, 400, 300)
    const transcript = document.createElement('div')
    document.body.appendChild(transcript)
    render(<Real frame={frame} open={vi.fn()} />)
    enter(other)
    frame.focus()
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, win)
    expect(chip()).not.toBeNull()
    // A streaming chat transcript scrolls on every line, and the frame stays put.
    act(() => { transcript.dispatchEvent(new Event('scroll')) })
    expect(chip()).not.toBeNull()
    // A scroll that carries the frame strands the button, so it goes.
    top = 40
    act(() => { document.dispatchEvent(new Event('scroll')) })
    expect(chip()).toBeNull()
  })

  it('measures from the frame now asking when a second frame asks while the button shows', () => {
    const other = realFrame().frame
    const a = realFrame()
    const b = realFrame()
    a.frame.getBoundingClientRect = () => new DOMRect(0, 100, 400, 300)
    b.frame.getBoundingClientRect = () => new DOMRect(0, 500, 400, 300)
    function Two() {
      const refA = useRef<HTMLIFrameElement | null>(a.frame)
      const refB = useRef<HTMLIFrameElement | null>(b.frame)
      return <>{useFrameLinkBridge([refA, refB], vi.fn(), focused)}</>
    }
    const transcript = document.createElement('div')
    document.body.appendChild(transcript)
    render(<Two />)
    enter(other)
    a.frame.focus()
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, a.win)
    expect(chip()).not.toBeNull()
    // A click inside frame B never reaches the dashboard, so the button stays and moves to B.
    b.frame.focus()
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, b.win)
    expect(chip()).not.toBeNull()
    act(() => { transcript.dispatchEvent(new Event('scroll')) })
    expect(chip()).not.toBeNull()
  })
})

describe('a page of this dashboard', () => {
  let uninstall: (() => void) | null = null
  afterEach(() => { uninstall?.(); uninstall = null })

  it('opens in place through the in-app navigator, not in a new tab', () => {
    const navigate = vi.fn()
    uninstall = setInternalNavHandler({ origins: [], open: navigate })
    const frame = fakeFrame()
    const open = vi.fn()
    render(<Host frame={frame} open={open} />)
    post({ type: OPEN_MESSAGE_TYPE, url: '/settings/security/rules?highlight=security.denied-commands' }, frame.contentWindow)
    expect(navigate).toHaveBeenCalledWith('/settings/security/rules?highlight=security.denied-commands')
    expect(open).not.toHaveBeenCalled()
  })

  it('opens a session link in place as a canonical chat path', () => {
    const navigate = vi.fn()
    uninstall = setInternalNavHandler({ origins: [], open: navigate })
    const frame = fakeFrame()
    const open = vi.fn()
    render(<Host frame={frame} open={open} />)
    post({ type: OPEN_MESSAGE_TYPE, url: '/chat?sid=chat-448-1793224442' }, frame.contentWindow)
    expect(navigate).toHaveBeenCalledWith('/chat?sid=chat-448-1793224442')
    expect(open).not.toHaveBeenCalled()
  })

  it('still opens in a new tab when the click asked for one', () => {
    const navigate = vi.fn()
    uninstall = setInternalNavHandler({ origins: [], open: navigate })
    const frame = fakeFrame()
    const open = vi.fn()
    render(<Host frame={frame} open={open} />)
    post({ type: OPEN_MESSAGE_TYPE, url: '/schedule', tab: true }, frame.contentWindow)
    expect(navigate).not.toHaveBeenCalled()
    expect(open).toHaveBeenCalledWith(`${window.location.origin}/schedule`)
  })

  it('opens a refused dashboard path, and any other site, in a new tab', () => {
    const navigate = vi.fn()
    uninstall = setInternalNavHandler({ origins: [], open: navigate })
    const frame = fakeFrame()
    const open = vi.fn()
    render(<Host frame={frame} open={open} />)
    post({ type: OPEN_MESSAGE_TYPE, url: '/projects?run=1' }, frame.contentWindow)
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, frame.contentWindow)
    expect(navigate).not.toHaveBeenCalled()
    expect(open.mock.calls).toEqual([[`${window.location.origin}/projects?run=1`], [URL_A]])
  })

  it('opens in a new tab when no in-app navigator is installed (a popout window)', () => {
    const frame = fakeFrame()
    const open = vi.fn()
    render(<Host frame={frame} open={open} />)
    post({ type: OPEN_MESSAGE_TYPE, url: '/schedule' }, frame.contentWindow)
    expect(open).toHaveBeenCalledWith(`${window.location.origin}/schedule`)
  })

  it('opens in place from the "Open" button when the click was not tied to the frame', () => {
    const navigate = vi.fn()
    uninstall = setInternalNavHandler({ origins: [], open: navigate })
    const { frame, win } = realFrame()
    const open = vi.fn()
    render(<LocalOverlayRoot><Host frame={frame} open={open} tied={() => false} /></LocalOverlayRoot>)
    post({ type: OPEN_MESSAGE_TYPE, url: '/schedule' }, win)
    expect(navigate).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: /^Open / }))
    expect(navigate).toHaveBeenCalledWith('/schedule')
    expect(open).not.toHaveBeenCalled()
  })
})

describe('a link the host claims', () => {
  let uninstall: (() => void) | null = null
  afterEach(() => { uninstall?.(); uninstall = null })

  it('names a link that opens in place by where it goes, with no new-window icon', () => {
    uninstall = setInternalNavHandler({ origins: [], open: vi.fn() })
    const { frame, win } = realFrame()
    render(<LocalOverlayRoot><Host frame={frame} open={vi.fn()} tied={() => false} /></LocalOverlayRoot>)
    post({ type: OPEN_MESSAGE_TYPE, url: '/chat?sid=chat-1-1797016549' }, win)
    expect(screen.getByRole('button', { name: 'Open chat' }).querySelector('svg')).toBeNull()
    post({ type: OPEN_MESSAGE_TYPE, url: '/schedule' }, win)
    expect(screen.getByRole('button', { name: 'Open Schedule' }).querySelector('svg')).toBeNull()
  })

  it('names each dashboard page by the name the dashboard gives it', () => {
    uninstall = setInternalNavHandler({ origins: [], open: vi.fn() })
    const { frame, win } = realFrame()
    render(<LocalOverlayRoot><Host frame={frame} open={vi.fn()} tied={() => false} /></LocalOverlayRoot>)
    const names: Array<[string, string]> = [
      ['/settings/general', 'Open Settings'],
      ['/capabilities?tab=skills', 'Open Skills'],
      ['/apps/library', 'Open Library'],
      ['/logs', 'Open Logs'],
      // A page with no rail row, Customize tab or Search Everywhere title.
      ['/crew-board', 'Open page'],
    ]
    for (const [url, name] of names) {
      post({ type: OPEN_MESSAGE_TYPE, url }, win)
      expect(screen.getByRole('button', { name })).toBeTruthy()
    }
  })

  it('names the host, with the new-window icon, for a link that opens a new tab', () => {
    uninstall = setInternalNavHandler({ origins: [], open: vi.fn() })
    const { frame, win } = realFrame()
    render(<LocalOverlayRoot><Host frame={frame} open={vi.fn()} tied={() => false} /></LocalOverlayRoot>)
    post({ type: OPEN_MESSAGE_TYPE, url: '/chat?sid=chat-1-1797016549', tab: true }, win)
    expect(screen.getByRole('button', { name: `Open ${window.location.host}` }).querySelector('svg')).not.toBeNull()
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, win)
    expect(screen.getByRole('button', { name: 'Open github.com' }).querySelector('svg')).not.toBeNull()
  })

  it('goes to the claim before the in-app navigator and the new tab', () => {
    const navigate = vi.fn()
    uninstall = setInternalNavHandler({ origins: [], open: navigate })
    const frame = fakeFrame()
    const open = vi.fn()
    const claim = vi.fn((url: string) => url.endsWith('/artifacts/receipt'))
    render(<Host frame={frame} open={open} claim={claim} />)
    post({ type: OPEN_MESSAGE_TYPE, url: '/artifacts/receipt' }, frame.contentWindow)
    expect(claim).toHaveBeenCalledWith(`${window.location.origin}/artifacts/receipt`)
    expect(navigate).not.toHaveBeenCalled()
    expect(open).not.toHaveBeenCalled()
  })

  it('leaves an unclaimed link to the in-app navigator or the new tab', () => {
    const navigate = vi.fn()
    uninstall = setInternalNavHandler({ origins: [], open: navigate })
    const frame = fakeFrame()
    const open = vi.fn()
    render(<Host frame={frame} open={open} claim={() => false} />)
    post({ type: OPEN_MESSAGE_TYPE, url: '/schedule' }, frame.contentWindow)
    post({ type: OPEN_MESSAGE_TYPE, url: URL_A }, frame.contentWindow)
    expect(navigate).toHaveBeenCalledWith('/schedule')
    expect(open).toHaveBeenCalledWith(URL_A)
  })

  it('is not asked for a click that asked for a new tab', () => {
    const frame = fakeFrame()
    const open = vi.fn()
    const claim = vi.fn(() => true)
    render(<Host frame={frame} open={open} claim={claim} />)
    post({ type: OPEN_MESSAGE_TYPE, url: '/artifacts/receipt', tab: true }, frame.contentWindow)
    expect(claim).not.toHaveBeenCalled()
    expect(open).toHaveBeenCalledWith(`${window.location.origin}/artifacts/receipt`)
  })

  it('is not asked without a click in the frame', () => {
    const frame = fakeFrame()
    const claim = vi.fn(() => true)
    function NoGesture() {
      const ref = useRef<HTMLIFrameElement | null>(frame)
      return <>{useFrameLinkBridge([ref], vi.fn(), () => false, () => true, undefined, undefined, claim)}</>
    }
    render(<NoGesture />)
    post({ type: OPEN_MESSAGE_TYPE, url: '/artifacts/receipt' }, frame.contentWindow)
    expect(claim).not.toHaveBeenCalled()
  })
})
