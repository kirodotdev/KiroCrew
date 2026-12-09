import React, { useState } from 'react'
import { act, cleanup, fireEvent, renderHook, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import NextPromptButton from '../components/NextPromptButton'
import type { ChatSection } from '../hooks/useChatNavigation'
import { useNextPromptBelow } from '../hooks/useNextPromptBelow'
import type { MinimapSide } from '../pages/chat/ChatSettings'
import TurnNavigationMinimap, { turnRailDrawn } from '../pages/chat/TurnNavigationMinimap'
import { notifyTurnStep, registerTurnStepper } from '../pages/chat/turnStep'
import { useTurnStepper } from '../pages/chat/useTurnStepper'
import { renderWithProviders } from './helpers'

/**
 * The next-prompt control in the scene of useTurnStepper.test.tsx: ten 100px
 * rows with hand-set rects, the reading line 120px below the scroller's top,
 * prompts at rows 0, 3, 6 and 8. An animation frame runs at once. The control
 * asks the real stepper where its next step lands.
 */

const LINE = 120
const TURNS: ChatSection[] = [0, 3, 6, 8].map((displayIdx, i) => ({
  id: `turn-${i}`, label: `prompt ${i + 1}`, prompt: `prompt ${i + 1}`, response: '', msgIdx: displayIdx, displayIdx,
}))

const mounted: HTMLElement[] = []
let frames: ReturnType<typeof vi.fn>
beforeEach(() => {
  frames = vi.fn((cb: FrameRequestCallback) => { cb(0); return 1 })
  vi.stubGlobal('requestAnimationFrame', frames)
  vi.stubGlobal('cancelAnimationFrame', vi.fn())
})
afterEach(() => {
  vi.unstubAllGlobals()
  for (const node of mounted.splice(0)) node.remove()
})

const setTop = (el: Element, top: number, height: number) => Object.defineProperty(el, 'getBoundingClientRect', {
  configurable: true, value: () => ({ top, bottom: top + height, left: 0, right: 0, width: 0, height, x: 0, y: top, toJSON: () => ({}) }),
})

/** A transcript with row `idx`'s top on the reading line; `scrollTo(idx)` moves it there and fires scroll. */
function transcript(idx: number) {
  const scroller = document.createElement('div')
  setTop(scroller, 0, 600)
  for (let i = 0; i < 10; i++) scroller.appendChild(document.createElement('div')).setAttribute('data-display-index', String(i))
  const place = (at: number) => scroller.querySelectorAll('[data-display-index]').forEach((row, i) => setTop(row, (i - at) * 100 + LINE, 100))
  place(idx)
  document.body.appendChild(scroller)
  mounted.push(scroller)
  const scrollTo = (at: number) => act(() => { place(at); scroller.dispatchEvent(new Event('scroll')) })
  return { scrollerRef: { current: scroller }, scrollTo }
}

type ScrollerRef = { current: HTMLElement | null }

/** The real stepper over `scrollerRef` with the control beside it and no minimap mounted. */
function Stepped({ scrollerRef, turns = TURNS, active = true, jump = () => {} }: { scrollerRef: ScrollerRef; turns?: readonly ChatSection[]; active?: boolean; jump?: (idx: number) => void }) {
  useTurnStepper({ active: true, turns, windowed: false, scrollerRef, landingInset: () => LINE, jump })
  return <NextPromptButton active={active} turns={turns} scrollerRef={scrollerRef} railDrawn={false} />
}

describe('useNextPromptBelow', () => {
  const run = (idx: number, turns: readonly ChatSection[] = TURNS, active = true) => {
    const t = transcript(idx)
    const props = { active, turns, scrollerRef: t.scrollerRef }
    const hook = renderHook((p: typeof props) => {
      useTurnStepper({ active: true, turns: p.turns, windowed: false, scrollerRef: p.scrollerRef, landingInset: () => LINE, jump: () => {} })
      return useNextPromptBelow(p)
    }, { initialProps: props })
    return { ...t, props, hook }
  }

  it('names the prompt Alt+Down would land on', () => {
    // A reply row (5) on the line, then a prompt (3) on it: both step to the prompt at 6.
    expect(run(5).hook.result.current).toEqual({ id: 'turn-2', label: 'prompt 3' })
    expect(run(3).hook.result.current).toEqual({ id: 'turn-2', label: 'prompt 3' })
  })

  it('is null on the last prompt, with no turns, and while inactive', () => {
    expect(run(8).hook.result.current).toBeNull()
    expect(run(5, []).hook.result.current).toBeNull()
    expect(run(5, TURNS, false).hook.result.current).toBeNull()
  })

  it('reads again on scroll', () => {
    const { hook, scrollTo } = run(5)
    scrollTo(7)
    expect(hook.result.current).toEqual({ id: 'turn-3', label: 'prompt 4' })
    scrollTo(8)
    expect(hook.result.current).toBeNull()
  })

  it('does not read on a streamed-token rebuild of the same turns, and reads at once when the shape changes', () => {
    const { hook, props } = run(8)
    const reads = frames.mock.calls.length
    expect(hook.result.current).toBeNull()
    hook.rerender({ ...props, turns: TURNS.map(turn => ({ ...turn, response: 'more' })) })
    expect(frames.mock.calls.length).toBe(reads)
    hook.rerender({ ...props, turns: [...TURNS, { ...TURNS[3], id: 'turn-4', displayIdx: 9 }] })
    expect(hook.result.current).toEqual({ id: 'turn-4', label: 'prompt 4' })
    expect(frames.mock.calls.length).toBe(reads)
  })

  it('reads once when it becomes active, before any frame runs', () => {
    frames.mockImplementation(() => 1)
    const { hook, props } = run(5, TURNS, false)
    expect(hook.result.current).toBeNull()
    hook.rerender({ ...props, active: true })
    expect(hook.result.current).toEqual({ id: 'turn-2', label: 'prompt 3' })
    expect(frames).not.toHaveBeenCalled()
  })

  it('schedules one read per frame however many scrolls and notifications arrive, and none after unmount', () => {
    const queued: FrameRequestCallback[] = []
    const cancel = vi.fn()
    frames.mockImplementation((cb: FrameRequestCallback) => { queued.push(cb); return queued.length })
    vi.stubGlobal('cancelAnimationFrame', cancel)
    const { hook, scrollTo } = run(5)
    // The stepper registers after the hook's first read; its notification is the one queued frame.
    expect(queued).toHaveLength(1)
    act(() => queued.shift()!(0))
    expect(hook.result.current).toEqual({ id: 'turn-2', label: 'prompt 3' })
    scrollTo(7)
    act(() => { notifyTurnStep(); notifyTurnStep() })
    scrollTo(7)
    scrollTo(8)
    expect(queued).toHaveLength(1)
    act(() => queued.shift()!(0))
    expect(hook.result.current).toBeNull()
    scrollTo(5)
    expect(queued).toHaveLength(1)
    hook.unmount()
    expect(cancel).toHaveBeenCalledTimes(1)
  })
})

describe('NextPromptButton', () => {
  const show = (idx: number, active = true) => renderWithProviders(<Stepped scrollerRef={transcript(idx).scrollerRef} active={active} />)
  const button = () => screen.queryByRole('button', { name: 'Next prompt' })

  it('shows a labelled button whose tooltip is the next prompt', () => {
    show(5)
    expect(button()?.getAttribute('title')).toBe('prompt 3')
  })

  it('is not rendered at the last prompt or when no stepper is active', () => {
    // One stepper at a time, as on the page: each scene unmounts before the next.
    const last = show(8)
    expect(button()).toBeNull()
    last.unmount()
    show(5, false)
    expect(button()).toBeNull()
  })

  it('a click, Enter and Space each step the registered stepper down one turn', async () => {
    const stepper = vi.fn((_dir: -1 | 1) => true)
    const unregister = registerTurnStepper(stepper, () => TURNS[2])
    try {
      renderWithProviders(<NextPromptButton active turns={TURNS} scrollerRef={transcript(5).scrollerRef} railDrawn={false} />)
      await userEvent.click(button()!)
      await userEvent.keyboard('{Enter}')
      await userEvent.keyboard(' ')
      expect(stepper.mock.calls).toEqual([[1], [1], [1]])
    } finally {
      act(() => unregister())
    }
  })

  it('does not take focus when it appears', () => {
    const field = document.body.appendChild(document.createElement('input'))
    mounted.push(field)
    field.focus()
    show(5)
    expect(button()).not.toBeNull()
    expect(document.activeElement).toBe(field)
  })
})

/**
 * The real stepper with two prompts sent one after the other (rows 0 and 1, no
 * reply between them) and a later prompt at row 3. The jump moves nothing, so
 * where a press starts from is the stepper's own memory of its last landing.
 */
describe('NextPromptButton with the turn stepper', () => {
  const ADJACENT: ChatSection[] = [0, 1, 3].map((displayIdx, i) => ({
    id: `pair-${i}`, label: `prompt ${i + 1}`, prompt: `prompt ${i + 1}`, response: '', msgIdx: displayIdx, displayIdx,
  }))

  function Scene({ jump, scrollerRef, turns }: { jump: (idx: number) => void; scrollerRef: ScrollerRef; turns: readonly ChatSection[] }) {
    return (
      <>
        <button type="button" data-testid="elsewhere">elsewhere</button>
        <Stepped scrollerRef={scrollerRef} turns={turns} jump={jump} />
      </>
    )
  }
  const mount = (turns: readonly ChatSection[] = ADJACENT, at = 0) => {
    const jump = vi.fn()
    renderWithProviders(<Scene jump={jump} scrollerRef={transcript(at).scrollerRef} turns={turns} />)
    const jumps = () => jump.mock.calls.map(call => call[0])
    const tooltip = () => screen.queryByRole('button', { name: 'Next prompt' })?.getAttribute('title') ?? null
    return { jumps, tooltip, press: () => screen.getByRole('button', { name: 'Next prompt' }) }
  }

  it('names the prompt after the pair once a press lands on its second prompt', async () => {
    const { jumps, tooltip, press } = mount()
    expect(tooltip()).toBe('prompt 2')
    await userEvent.click(press())
    expect(jumps()).toEqual([1])
    expect(tooltip()).toBe('prompt 3')
  })

  it('leaves once a press lands on the last prompt, with a reply below and nothing scrolled', async () => {
    // The chat's last two prompts (rows 2 and 3) are sent back to back; the reply below fills rows 4 to 9.
    const LAST_PAIR = [0, 2, 3].map((displayIdx, i) => ({ ...ADJACENT[i], displayIdx, msgIdx: displayIdx }))
    const { jumps, tooltip, press } = mount(LAST_PAIR, 2)
    expect(tooltip()).toBe('prompt 3')
    await userEvent.click(press())
    expect(jumps()).toEqual([3])
    expect(tooltip()).toBeNull()
  })

  it('names the reading line\'s next prompt again after a press elsewhere, with no scroll', async () => {
    const { tooltip, press } = mount()
    await userEvent.click(press())
    expect(tooltip()).toBe('prompt 3')
    await userEvent.click(screen.getByTestId('elsewhere'))
    expect(tooltip()).toBe('prompt 2')
  })

  it('continues past the pair with a pointer press', async () => {
    const { jumps, press } = mount()
    await userEvent.click(press())
    await userEvent.click(press())
    expect(jumps()).toEqual([1, 3])
  })

  it('continues past the pair with Enter', async () => {
    const { jumps, press } = mount()
    press().focus()
    await userEvent.keyboard('{Enter}')
    await userEvent.keyboard('{Enter}')
    expect(jumps()).toEqual([1, 3])
  })

  it('continues past the pair with a tap', () => {
    const { jumps, press } = mount()
    for (let i = 0; i < 2; i++) { fireEvent.touchStart(press()); fireEvent.click(press()) }
    expect(jumps()).toEqual([1, 3])
  })

  it('starts again from the reading line after a press elsewhere', async () => {
    const { jumps, press } = mount()
    await userEvent.click(press())
    await userEvent.click(screen.getByTestId('elsewhere'))
    await userEvent.click(press())
    expect(jumps()).toEqual([1, 1])
  })

  it('starts again from the reading line after a key elsewhere or a wheel turn', async () => {
    const { jumps, press } = mount()
    await userEvent.click(press())
    fireEvent.keyDown(document.body, { key: 'a', code: 'KeyA' })
    await userEvent.click(press())
    fireEvent.wheel(document.body)
    await userEvent.click(press())
    expect(jumps()).toEqual([1, 1, 1])
  })
})

describe('NextPromptButton leaving under a keyboard press', () => {
  /** The dock's shape: the composer, the jump-to-bottom pill and the control share a wrapper. */
  function dock({ pill }: { pill: boolean }) {
    const t = transcript(5)
    t.scrollerRef.current.tabIndex = -1
    const view = renderWithProviders(
      <div>
        <textarea data-composer-input="" aria-label="message" />
        {pill && <button type="button" data-testid="jump-to-bottom">bottom</button>}
        <Stepped scrollerRef={t.scrollerRef} />
      </div>,
    )
    const leave = () => view.rerender(
      <div>
        <textarea data-composer-input="" aria-label="message" />
        {pill && <button type="button" data-testid="jump-to-bottom">bottom</button>}
        <Stepped scrollerRef={t.scrollerRef} active={false} />
      </div>,
    )
    return { ...t, leave, composer: document.querySelector('textarea')! }
  }
  const control = () => screen.getByRole('button', { name: 'Next prompt' })

  it('hands focus to the transcript even while the jump-to-bottom pill is on screen, never to the pill or the composer', () => {
    const { leave, scrollerRef, composer } = dock({ pill: true })
    control().focus()
    leave()
    expect(screen.queryByRole('button', { name: 'Next prompt' })).toBeNull()
    expect(document.activeElement).toBe(scrollerRef.current)
    expect(document.activeElement).not.toBe(screen.getByTestId('jump-to-bottom'))
    expect(document.activeElement).not.toBe(composer)
  })

  it('hands focus to the transcript when the pill is not on screen', () => {
    const { leave, scrollerRef, composer } = dock({ pill: false })
    control().focus()
    leave()
    expect(document.activeElement).toBe(scrollerRef.current)
    expect(document.activeElement).not.toBe(composer)
  })

  it('moves nobody after a pointer press or when focus is elsewhere', async () => {
    const { leave, composer } = dock({ pill: true })
    await userEvent.click(control())
    leave()
    expect(document.activeElement).not.toBe(screen.queryByTestId('jump-to-bottom'))
    expect(document.activeElement).not.toBe(composer)
  })
})

/**
 * Where the control shows: only where the turn minimap is not drawn. Only the
 * rail measures (`turnRailDrawn`); the scene holds its `onDrawnChange` report
 * as the page does and hands it to the control. The scene starts on a wide
 * fine-pointer layout (1280px window, 1100px pane, a 100px gutter beside the
 * 900px column), where the rail is drawn; each case then moves the layout.
 */
describe('NextPromptButton where the turn minimap is hidden', () => {
  let observed: Array<{ target: Element; cb: () => void }>
  let coarseListeners: Array<() => void>
  let coarse = false

  beforeEach(() => {
    observed = []
    coarseListeners = []
    coarse = false
    vi.stubGlobal('innerWidth', 1280)
    vi.stubGlobal('ResizeObserver', class {
      private readonly cb: () => void
      constructor(cb: () => void) { this.cb = cb }
      observe(target: Element) { observed.push({ target, cb: this.cb }) }
      disconnect() {}
    })
    vi.stubGlobal('matchMedia', (query: string) => ({
      get matches() { return query === '(pointer: coarse)' && coarse },
      addEventListener: (_type: string, cb: () => void) => { coarseListeners.push(cb) },
      removeEventListener: (_type: string, cb: () => void) => { coarseListeners = coarseListeners.filter(item => item !== cb) },
    }))
  })

  const setPane = (scroller: HTMLElement, width: number) => Object.defineProperty(scroller, 'clientWidth', { configurable: true, value: width })
  const setWindow = (width: number) => act(() => { vi.stubGlobal('innerWidth', width); window.dispatchEvent(new Event('resize')) })
  const resizePane = (scroller: HTMLElement, width: number) => act(() => { setPane(scroller, width); observed.filter(item => item.target === scroller).forEach(item => item.cb()) })
  const setCoarse = (value: boolean) => act(() => { coarse = value; coarseListeners.forEach(cb => cb()) })
  const control = () => screen.queryByRole('button', { name: 'Next prompt' })
  const rail = () => screen.queryByTestId('turn-navigation-minimap')

  function wide(side: MinimapSide = 'left') {
    const { scrollerRef } = transcript(5)
    setPane(scrollerRef.current, 1100)
    const railRef = { current: scrollerRef.current as HTMLDivElement }
    function Scene({ withRail }: { withRail: boolean }) {
      const [railDrawn, setRailDrawn] = useState(false)
      useTurnStepper({ active: true, turns: TURNS, windowed: false, scrollerRef, landingInset: () => LINE, jump: () => {} })
      return (
        <>
          {withRail && <TurnNavigationMinimap items={TURNS} scrollerRef={railRef} onNavigate={() => {}} side={side} onDrawnChange={setRailDrawn} />}
          <NextPromptButton active turns={TURNS} scrollerRef={scrollerRef} railDrawn={railDrawn} />
        </>
      )
    }
    const view = renderWithProviders(<Scene withRail />)
    wideView = { unmountRail: () => view.rerender(<Scene withRail={false} />) }
    return scrollerRef.current
  }
  let wideView: { unmountRail: () => void }

  it('is absent on a wide fine-pointer layout with a gutter, on either side', () => {
    wide()
    expect(rail()).not.toBeNull()
    expect(control()).toBeNull()
  })

  it('is absent on the right side too while the right gutter is free', () => {
    wide('right')
    expect(rail()).not.toBeNull()
    expect(control()).toBeNull()
  })

  it('appears below 768px of window width', () => {
    wide()
    expect(control()).toBeNull()
    setWindow(700)
    expect(rail()).toBeNull()
    expect(control()).not.toBeNull()
  })

  it('appears with a pane under 560px, and is absent again when the pane widens past the line', () => {
    const scroller = wide()
    resizePane(scroller, 500)
    expect(rail()).toBeNull()
    expect(control()).not.toBeNull()
    resizePane(scroller, 1100)
    expect(rail()).not.toBeNull()
    expect(control()).toBeNull()
  })

  it('appears on a coarse pointer, and leaves when the pointer is fine again', () => {
    wide()
    setCoarse(true)
    expect(rail()).toBeNull()
    expect(control()).not.toBeNull()
    setCoarse(false)
    expect(rail()).not.toBeNull()
    expect(control()).toBeNull()
  })

  it('appears when the column leaves no gutter on the configured side', () => {
    const scroller = wide()
    expect(control()).toBeNull()
    resizePane(scroller, 900)
    expect(rail()).toBeNull()
    expect(control()).not.toBeNull()
  })

  it('appears when the content column widens into the gutter on a scroll, with the pane unchanged', () => {
    const scroller = wide()
    expect(rail()).not.toBeNull()
    expect(control()).toBeNull()
    // Content Width Compact to Full: a 1050px column in the 1100px pane leaves 25px.
    try {
      act(() => { document.body.style.setProperty('--mc-content-width', '1050px'); scroller.dispatchEvent(new Event('scroll')) })
      expect(rail()).toBeNull()
      expect(control()).not.toBeNull()
    } finally {
      document.body.style.removeProperty('--mc-content-width')
    }
  })

  it('appears again when the rail unmounts', () => {
    wide()
    expect(control()).toBeNull()
    wideView.unmountRail()
    expect(rail()).toBeNull()
    expect(control()).not.toBeNull()
  })

  it('and the rail never both show and never both hide for one layout', () => {
    const cases: Array<{ name: string; window: number; pane: number; coarse: boolean; drawn: boolean }> = [
      { name: 'wide, fine pointer', window: 1280, pane: 1100, coarse: false, drawn: true },
      { name: 'window under 768px', window: 700, pane: 1100, coarse: false, drawn: false },
      { name: 'pane under 560px', window: 1280, pane: 500, coarse: false, drawn: false },
      { name: 'coarse pointer', window: 1280, pane: 1100, coarse: true, drawn: false },
    ]
    for (const layout of cases) {
      vi.stubGlobal('innerWidth', layout.window)
      coarse = layout.coarse
      const scroller = wide()
      resizePane(scroller, layout.pane)
      setWindow(layout.window)
      expect(turnRailDrawn(scroller, 'left', TURNS.length, layout.coarse), layout.name).toBe(layout.drawn)
      expect(rail() !== null, `${layout.name}: rail`).toBe(layout.drawn)
      expect(control() !== null, `${layout.name}: control`).toBe(!layout.drawn)
      cleanup()
    }
  })

  it('counts turns in the rule: one turn draws no rail', () => {
    const scroller = wide()
    expect(turnRailDrawn(scroller, 'left', 1, false)).toBe(false)
    expect(turnRailDrawn(scroller, 'left', 2, false)).toBe(true)
  })
})

/**
 * While the rail is drawn the control cannot show, so its hook stays idle: no
 * scroll listener on the scroller. When the rail goes, the control is in the
 * commit that says so, with no animation frame run in between.
 */
describe('NextPromptButton while the rail is drawn', () => {
  function setup() {
    const t = transcript(5)
    const added = vi.spyOn(t.scrollerRef.current, 'addEventListener')
    const removed = vi.spyOn(t.scrollerRef.current, 'removeEventListener')
    const scrolls = (spy: typeof added) => spy.mock.calls.filter(([type]) => type === 'scroll').length
    // Frames never run: anything that appears did so in the layout effect, not a frame.
    frames.mockImplementation(() => 1)
    function Scene({ railDrawn }: { railDrawn: boolean }) {
      useTurnStepper({ active: true, turns: TURNS, windowed: false, scrollerRef: t.scrollerRef, landingInset: () => LINE, jump: () => {} })
      return <NextPromptButton active turns={TURNS} scrollerRef={t.scrollerRef} railDrawn={railDrawn} />
    }
    const view = renderWithProviders(<Scene railDrawn />)
    return { view, Scene, added, removed, scrolls, frames }
  }
  const control = () => screen.queryByRole('button', { name: 'Next prompt' })

  it('keeps no scroll listener and schedules no frame on the scroller', () => {
    const { added, scrolls, frames: raf } = setup()
    expect(control()).toBeNull()
    expect(scrolls(added)).toBe(0)
    expect(raf).not.toHaveBeenCalled()
  })

  it('shows the control in the commit that hides the rail, and drops its listener when the rail returns', () => {
    const { view, Scene, added, removed, scrolls } = setup()
    view.rerender(<Scene railDrawn={false} />)
    expect(control()?.getAttribute('title')).toBe('prompt 3')
    expect(scrolls(added)).toBe(1)
    view.rerender(<Scene railDrawn />)
    expect(control()).toBeNull()
    expect(scrolls(removed)).toBe(1)
  })
})
