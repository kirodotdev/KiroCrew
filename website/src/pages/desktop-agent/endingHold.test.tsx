/**
 * The life of an ending's hold, on the real view (`useIslandView`) and the real
 * face (`Mark`): what holds it, when that came, and how it goes. A pointer over
 * the face or the person's focus inside it holds the ending and sees it, from
 * before the run ended, while it reads or in the middle of its fade; a focus
 * the panel carried there does neither, and nor does one the window gives back
 * to the orb as it takes the keys again. However it goes (a leave, a card in
 * the face's place, the opened run), the whole reading time starts again.
 */
import { useLayoutEffect } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { carryFocus } from '../../lib/quietFocusReturn'
import { MARK_FADE_MS, REPLY_CAPTION_MS, useIslandView, type IslandViewState } from './useIslandView'
import { Mark } from './DesktopAgentOrb'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'
import type { DesktopAgentStep } from './desktopAgentSteps'

const STEPS = [{ id: 'a', tool: 'click', app: 'Notes', failed: false, returned: true }] as unknown as DesktopAgentStep[]
const nothing = () => {}
const hide = vi.fn()
let view: IslandViewState

function Panel({ live, card = false, request = 'r1' }: { live: boolean; card?: boolean; request?: string }) {
  view = useIslandView({
    live, chat: 'desktop-1', steps: STEPS, reply: live ? '' : 'It is 4.', replyLast: true, request, reason: live ? '' : 'done', failure: '', alert: '', inView: true,
    cardUp: card, cardFace: card, summons: 0, foldable: false, still: false, hide,
  })
  // The surface shows each face at once here.
  useLayoutEffect(() => { view.show(true) })
  const panel = {
    live, run: live ? 'running' : 'idle', sending: false, listening: false, speaking: false, text: '', feed: { steps: STEPS, reply: '' },
    handsFree: { open: false, level: 0, pulse: 0 }, stop: nothing, resume: nothing,
  } as unknown as DesktopAgentPanel
  return view.view === 'mark'
    ? <Mark panel={panel} view={view} slot="done" status="Working" step="" stopping={false} still={false} press={{ onPointerDown: nothing }} />
    : <div data-testid="another-face" />
}

const face = () => screen.getByTestId('desktop-agent-mark-face')
const orb = () => screen.getByTestId('desktop-agent-mark')
const after = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  // The face lays out under the pointer, which these events put at its corner.
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 130, 36))
})
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); hide.mockReset() })

const COMES = {
  pointer: () => { fireEvent.pointerEnter(face()) },
  focus: () => { act(() => { orb().focus() }) },
  both: () => { fireEvent.pointerEnter(face()); act(() => { orb().focus() }) },
} as const
const GOES = {
  leaves: () => { act(() => { (document.activeElement as HTMLElement | null)?.blur() }); fireEvent.pointerLeave(face()) },
  'a card takes the face, and gives it back': (show: (card: boolean) => void) => { show(true); expect(screen.getByTestId('another-face')).toBeInTheDocument(); show(false) },
} as const
const PHASES = ['before the run ended', 'while it reads', 'in its fade'] as const

const cells = PHASES.flatMap(phase => (Object.keys(COMES) as (keyof typeof COMES)[]).flatMap(what => (Object.keys(GOES) as (keyof typeof GOES)[]).flatMap(how => [false, true].map(strict => [phase, what, how, strict] as const))))

describe('the hold of an ending', () => {
  it.each(cells)('%s, %s holds it; %s (Strict Mode %s), then it reads its whole time again and goes', (phase, what, how, reactStrictMode) => {
    const r = render(<Panel live />, { reactStrictMode })
    if (phase === 'before the run ended') COMES[what]()
    r.rerender(<Panel live={false} />)
    expect(view.ending).toBe('done')
    if (phase === 'while it reads') { after(REPLY_CAPTION_MS / 2); COMES[what]() }
    if (phase === 'in its fade') {
      after(REPLY_CAPTION_MS)
      expect(view.fading).toBe(true)
      after(MARK_FADE_MS / 2)
      COMES[what]()
    }
    expect(view.fading).toBe(false)
    expect(view.unread).toBeNull()
    after(REPLY_CAPTION_MS * 3)
    expect(view.fading).toBe(false)
    expect(hide).not.toHaveBeenCalled()
    GOES[how](card => r.rerender(<Panel live={false} card={card} />))
    after(REPLY_CAPTION_MS - 1)
    expect(view.fading).toBe(false)
    after(1)
    expect(view.fading).toBe(true)
    after(MARK_FADE_MS)
    expect(hide).toHaveBeenCalledTimes(1)
  })

  it.each(PHASES)('%s, a focus the panel carried to the orb neither holds nor sees it', phase => {
    const r = render(<Panel live />)
    const carry = () => { act(() => { carryFocus(orb()) }) }
    if (phase === 'before the run ended') carry()
    r.rerender(<Panel live={false} />)
    if (phase === 'while it reads') carry()
    after(REPLY_CAPTION_MS)
    if (phase === 'in its fade') carry()
    expect(document.activeElement).toBe(orb())
    expect(view.fading).toBe(true)
    after(MARK_FADE_MS)
    expect(hide).toHaveBeenCalledTimes(1)
    expect(view.unread).toBe('done')
  })

  /** The window loses the keys and gets them back, in the browser's order: the
   *  focused element, then the window; the window, then the element. */
  const windowLeaves = () => { act(() => { fireEvent.blur(orb()); fireEvent.blur(window) }) }
  const windowReturns = () => { act(() => { fireEvent.focus(window); fireEvent.focus(orb()) }) }

  it.each([['carried', () => { act(() => { carryFocus(orb()) }) }], ['the person\'s', () => { act(() => { orb().focus() }) }]] as const)('the window back with the keys, on an orb whose focus was %s, neither sees nor holds an ending that came meanwhile', (_whose, comes) => {
    const r = render(<Panel live />)
    comes()
    windowLeaves()
    r.rerender(<Panel live={false} />)
    expect(view.unread).toBe('done')
    windowReturns()
    expect(document.activeElement).toBe(orb())
    expect(view.unread).toBe('done')
    after(REPLY_CAPTION_MS)
    expect(view.fading).toBe(true)
    // Moved there by the person once the window is back, it counts.
    act(() => { orb().blur() })
    act(() => { orb().focus() })
    expect(view.unread).toBeNull()
    expect(view.fading).toBe(false)
  })

  it.each([false, true])('a control that goes with the run, the pointer on it, says no leave: the ending is unread and fades, and holds again if the pointer is there still (Strict Mode %s)', reactStrictMode => {
    const r = render(<Panel live />, { reactStrictMode })
    const stop = screen.getByTestId('desktop-agent-stop')
    fireEvent.pointerEnter(face())
    fireEvent.pointerMove(stop)
    r.rerender(<Panel live={false} />)
    expect(stop).not.toBeInTheDocument()
    expect(view.unread).toBe('done')
    after(REPLY_CAPTION_MS)
    expect(view.fading).toBe(true)
    fireEvent.pointerMove(face())
    expect(view.unread).toBeNull()
    expect(view.fading).toBe(false)
  })

  it('one of two that hold it goes: the other holds it on', () => {
    const r = render(<Panel live />)
    r.rerender(<Panel live={false} />)
    COMES.both()
    fireEvent.pointerLeave(face())
    after(REPLY_CAPTION_MS * 2)
    expect(view.fading).toBe(false)
    act(() => { orb().blur() })
    after(REPLY_CAPTION_MS)
    expect(view.fading).toBe(true)
  })

  it('an ending held as the person opens the run holds no later one', () => {
    const r = render(<Panel live />)
    COMES.pointer()
    r.rerender(<Panel live={false} />)
    act(() => { view.expand() })
    r.rerender(<Panel live request="r2" />)
    r.rerender(<Panel live={false} request="r2" />)
    expect(view.ending).toBe('done')
    after(REPLY_CAPTION_MS)
    expect(view.fading).toBe(true)
  })
})
