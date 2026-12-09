import React from 'react'
import { act, renderHook, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import NextPromptButton from '../components/NextPromptButton'
import type { ChatSection } from '../hooks/useChatNavigation'
import { useNextPromptBelow } from '../hooks/useNextPromptBelow'
import { registerTurnStepper } from '../pages/chat/turnStep'
import { renderWithProviders } from './helpers'

/**
 * The next-prompt control in the scene of useTurnStepper.test.tsx: ten 100px
 * rows with hand-set rects, the reading line 120px below the scroller's top,
 * prompts at rows 0, 3, 6 and 8. An animation frame runs at once.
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

describe('useNextPromptBelow', () => {
  const run = (idx: number, turns: readonly ChatSection[] = TURNS, active = true) => {
    const t = transcript(idx)
    const props = { active, turns, scrollerRef: t.scrollerRef, landingInset: () => LINE }
    return { ...t, props, hook: renderHook(p => useNextPromptBelow(p), { initialProps: props }) }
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

  it('does not read on a streamed-token rebuild of the same turns', () => {
    const { hook, props } = run(5)
    const reads = frames.mock.calls.length
    hook.rerender({ ...props, turns: TURNS.map(turn => ({ ...turn, response: 'more' })) })
    expect(frames.mock.calls.length).toBe(reads)
    hook.rerender({ ...props, turns: [...TURNS, { ...TURNS[3], id: 'turn-4', displayIdx: 9 }] })
    expect(frames.mock.calls.length).toBe(reads + 1)
  })
})

describe('NextPromptButton', () => {
  const stepper = vi.fn((_dir: -1 | 1) => true)
  let unregister = () => {}
  beforeEach(() => { stepper.mockClear(); unregister = registerTurnStepper(stepper) })
  afterEach(() => unregister())

  const show = (idx: number, active = true) => renderWithProviders(
    <NextPromptButton active={active} turns={TURNS} scrollerRef={transcript(idx).scrollerRef} landingInset={() => LINE} />,
  )
  const button = () => screen.queryByRole('button', { name: 'Next prompt' })

  it('shows a labelled button whose tooltip is the next prompt', () => {
    show(5)
    expect(button()?.getAttribute('title')).toBe('prompt 3')
  })

  it('is not rendered at the last prompt or when no stepper is active', () => {
    show(8)
    show(5, false)
    expect(button()).toBeNull()
  })

  it('a click, Enter and Space each step the registered stepper down one turn', async () => {
    show(5)
    await userEvent.click(button()!)
    await userEvent.keyboard('{Enter}')
    await userEvent.keyboard(' ')
    expect(stepper.mock.calls).toEqual([[1], [1], [1]])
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
