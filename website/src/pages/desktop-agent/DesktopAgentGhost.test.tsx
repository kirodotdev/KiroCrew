/**
 * The ghost and its ring (`DesktopAgentGhost.tsx`): the pose for each mood
 * (pose-1 while a reply is read aloud, pose-8 while a card waits), a new pose
 * dissolving in over the one it replaces so the orb always shows a ghost, a ring
 * hidden from a screen reader with a still form under reduced motion, and
 * the one control for kept words, with Not sent in words before it as its
 * status, and a line that runs out, not drawn under reduced motion.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useMemo } from 'react'
import { act, render, screen, waitFor } from '@testing-library/react'
import { GHOST_POSE_URLS } from '../../components/GhostPoses'
import { i18nT } from '../../i18n/t'
import { OrbRing, SurfaceGhost, TakeHeard, hearingWidth } from './DesktopAgentGhost'
import { FOLLOW_UP_MS } from './handsFree'

const motion = vi.hoisted(() => ({ reduced: false }))
const pulses = vi.hoisted(() => vi.fn())
/** The options of every move played with `useAnimate`. */
const played = vi.hoisted(() => [] as { duration?: number; repeat?: number }[])
vi.mock('framer-motion', async original => {
  const real = await original<typeof import('framer-motion')>()
  return {
    ...real,
    useAnimate: <T extends Element>() => {
      const [scope, animate] = real.useAnimate<T>()
      return useMemo(() => [scope, (...args: Parameters<typeof animate>) => { played.push(args[2] as { duration?: number; repeat?: number }); return animate(...args) }] as const, [scope, animate])
    },
    useAnimationControls: () => {
      const controls = real.useAnimationControls()
      return useMemo(() => ({ ...controls, start: (...args: Parameters<typeof controls.start>) => { pulses(); return controls.start(...args) } }), [controls])
    },
  }
})
vi.mock('../../hooks/useReducedMotion', () => ({ useReducedMotion: () => motion.reduced }))

describe('SurfaceGhost', () => {
  it.each([
    ['speaking', 0, 'pose-1'],
    ['waiting', 7, 'pose-8'],
    ['idle', 1, 'pose-2'],
    ['working', 4, 'pose-5'],
  ] as const)('shows %s as GHOST_POSE_URLS[%i], %s', (mood, index) => {
    render(<SurfaceGhost mood={mood} still />)
    const art = screen.getByTestId('desktop-agent-ghost')
    // GHOST_POSE_URLS lists pose-1 to pose-8 in order.
    expect(art).toHaveAttribute('src', GHOST_POSE_URLS[index])
    expect(art).toHaveAttribute('aria-hidden', 'true')
  })

  it('sits in the orb\'s 36 pt spot at the top left, and lets every press through', () => {
    render(<SurfaceGhost mood="idle" still={false} />)
    const spot = screen.getByTestId('desktop-agent-ghost-spot')
    expect(spot).toHaveClass('top-0', 'left-0', 'size-9', 'pointer-events-none')
    expect(spot).toHaveAttribute('aria-hidden', 'true')
  })

  it('moves with its state, and holds still under reduced motion', () => {
    const life = () => screen.getByTestId('desktop-agent-ghost-body').dataset.desktopAgentLife
    const view = render(<SurfaceGhost mood="working" still={false} life="work" />)
    expect(life()).toBe('work')
    view.rerender(<SurfaceGhost mood="working" still life="work" />)
    expect(life()).toBe('none')
  })

  it('loops nothing while something waits for the person', () => {
    const loops = () => played.filter(p => p.repeat)
    played.length = 0
    const view = render(<SurfaceGhost mood="working" still={false} life="work" ring="working" />)
    expect(loops()).not.toEqual([])
    played.length = 0
    view.rerender(<SurfaceGhost mood="waiting" still={false} ring="attention" />)
    expect(played).not.toEqual([])
    expect(loops()).toEqual([])
  })

  it('pulses once for each count, and not again as the panel shows after it was hidden', () => {
    pulses.mockClear()
    const view = render(<SurfaceGhost mood="listening" still={false} pulse={0} />)
    view.rerender(<SurfaceGhost mood="listening" still={false} pulse={1} />)
    expect(pulses).toHaveBeenCalledTimes(1)
    view.rerender(<SurfaceGhost mood="listening" still pulse={1} />)
    view.rerender(<SurfaceGhost mood="listening" still={false} pulse={1} />)
    expect(pulses).toHaveBeenCalledTimes(1)
    view.rerender(<SurfaceGhost mood="listening" still={false} pulse={2} />)
    expect(pulses).toHaveBeenCalledTimes(2)
  })

  it('at rest it stirs now and then, looks the other way every third time, and nothing moves in between', () => {
    vi.useFakeTimers()
    const moves: { on: string; options: KeyframeAnimationOptions; cancel: () => void }[] = []
    const real = Element.prototype.animate
    Element.prototype.animate = function (this: HTMLElement, _frames, options) {
      const move = { on: this.dataset.stirs ?? '', options: options as KeyframeAnimationOptions, cancel: vi.fn() }
      moves.push(move)
      return move as unknown as Animation
    }
    try {
      const mood = () => screen.getByTestId('desktop-agent-ghost').dataset.mood
      const pass = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })
      const loops = () => played.filter(p => p.repeat)
      played.length = 0
      const view = render(<SurfaceGhost mood="idle" still={false} life="rest" light />)
      expect(moves).toEqual([])
      pass(650)
      expect(moves.map(m => m.on).sort()).toEqual(['blink', 'body', 'glint', 'glow'])
      // Each ends by itself, and is drawn in steps.
      for (const { options } of moves) {
        expect(options.duration).toBe(1_500)
        expect(options.easing).toMatch(/^steps\(/)
        expect(options.iterations ?? 1).toBe(1)
      }
      pass(6_900)
      expect(moves).toHaveLength(4)
      pass(2_200)
      expect(moves).toHaveLength(8)
      expect(mood()).toBe('idle')
      pass(7_400)
      // The third: the pose that looks the other way has no eyes to close.
      expect(moves).toHaveLength(11)
      expect(mood()).toBe('listening')
      pass(1_500)
      expect(mood()).toBe('idle')
      expect(moves).toHaveLength(11)
      expect(loops()).toEqual([])
      view.rerender(<SurfaceGhost mood="idle" still life="rest" light />)
      expect(moves.at(-1)?.cancel).toHaveBeenCalled()
      pass(60_000)
      expect(moves).toHaveLength(11)
      expect(mood()).toBe('idle')
    } finally {
      Element.prototype.animate = real
      vi.useRealTimers()
    }
  })

  it('under a mark of its own only the light stirs, and a run or a card keeps its own move', () => {
    vi.useFakeTimers()
    const on: string[] = []
    const real = Element.prototype.animate
    Element.prototype.animate = function (this: HTMLElement) { on.push(this.dataset.stirs ?? ''); return { cancel: () => {} } as Animation }
    try {
      const view = render(<SurfaceGhost mood="stopped" still={false} mark="warning" light />)
      act(() => { vi.advanceTimersByTime(700) })
      expect(on.sort()).toEqual(['glint', 'glow'])
      on.length = 0
      view.rerender(<SurfaceGhost mood="working" still={false} life="work" ring="working" light />)
      act(() => { vi.advanceTimersByTime(60_000) })
      expect(on).toEqual([])
    } finally {
      Element.prototype.animate = real
      vi.useRealTimers()
    }
  })

  it('a ghost that stops in the middle of a stir stands still at once', () => {
    vi.useFakeTimers()
    const moves: { on: string; cancel: () => void }[] = []
    const real = Element.prototype.animate
    Element.prototype.animate = function (this: HTMLElement) {
      const move = { on: this.dataset.stirs ?? '', cancel: vi.fn() }
      moves.push(move)
      return move as unknown as Animation
    }
    try {
      const view = render(<SurfaceGhost mood="idle" still={false} life="rest" light />)
      act(() => { vi.advanceTimersByTime(700) })
      const lean = moves.find(move => move.on === 'body')
      expect(lean?.cancel).not.toHaveBeenCalled()
      view.rerender(<SurfaceGhost mood="stopped" still={false} mark="warning" light />)
      expect(lean?.cancel).toHaveBeenCalled()
      act(() => { vi.advanceTimersByTime(60_000) })
      expect(moves.filter(move => move.on === 'body')).toEqual([lean])
      expect(moves.filter(move => move.on === 'glow').length).toBeGreaterThan(1)
    } finally {
      Element.prototype.animate = real
      vi.useRealTimers()
    }
  })

  it.each(['needs', 'paused', 'done', 'stopped', 'notdone', 'warning', 'mic', 'speaking', 'draft'] as const)('the mark %s has a shape of its own, whole inside the icon, and is no word', mark => {
    render(<SurfaceGhost mood="idle" still mark={mark} light />)
    const badge = screen.getByTestId('desktop-agent-icon-mark')
    expect(badge).toHaveAttribute('data-mark', mark)
    expect(badge.textContent).toBe('')
    expect(badge).toHaveClass('right-1', 'bottom-1')
    expect(badge.querySelector('svg') === null).toBe(mark === 'draft')
    expect(screen.getByTestId('desktop-agent-ghost-spot')).toHaveAttribute('aria-hidden', 'true')
  })

  it('a new pose dissolves in over the one it replaces, which stays until it has faded out', async () => {
    const view = render(<SurfaceGhost mood="working" still={false} life="work" />)
    const before = screen.getByTestId('desktop-agent-ghost')
    view.rerender(<SurfaceGhost mood="done" still={false} />)
    const poses = screen.getByTestId('desktop-agent-ghost-poses')
    // Both in the orb: the pose before, on its way out and named nothing, and the new one.
    expect(poses.querySelectorAll('img')).toHaveLength(2)
    expect(poses).toContainElement(before)
    expect(before).not.toHaveAttribute('data-testid')
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'done')
    // They add up in a group of their own, so the two always make one ghost.
    expect(poses).toHaveClass('isolate')
    for (const pose of poses.querySelectorAll('img')) expect(pose).toHaveClass('mix-blend-plus-lighter')
    await waitFor(() => expect(poses.querySelectorAll('img')).toHaveLength(1))
    expect(poses).not.toContainElement(before)
  })

  it('a pose that comes back while it fades out comes in as a new one, and the one on its way out leaves', async () => {
    const view = render(<SurfaceGhost mood="idle" still={false} />)
    const first = screen.getByTestId('desktop-agent-ghost')
    view.rerender(<SurfaceGhost mood="working" still={false} />)
    view.rerender(<SurfaceGhost mood="idle" still={false} />)
    const back = screen.getByTestId('desktop-agent-ghost')
    expect(back).toHaveAttribute('data-mood', 'idle')
    expect(back).not.toBe(first)
    expect(first).not.toHaveAttribute('data-testid')
    const poses = screen.getByTestId('desktop-agent-ghost-poses')
    await waitFor(() => expect(poses.querySelectorAll('img')).toHaveLength(1))
    expect(poses).toContainElement(back)
    await waitFor(() => expect(back.style.opacity).toBe('1'))
  })

  it('the art is never drawn anew when the work starts or ends', () => {
    const view = render(<SurfaceGhost mood="working" still={false} />)
    const art = screen.getByTestId('desktop-agent-ghost')
    view.rerender(<SurfaceGhost mood="working" still={false} life="work" />)
    expect(screen.getByTestId('desktop-agent-ghost')).toBe(art)
    view.rerender(<SurfaceGhost mood="working" still={false} />)
    expect(screen.getByTestId('desktop-agent-ghost')).toBe(art)
    expect(screen.getByTestId('desktop-agent-ghost-poses').querySelectorAll('img')).toHaveLength(1)
  })

  it('under reduced motion a new pose takes the old one\'s place in the same frame', () => {
    const view = render(<SurfaceGhost mood="working" still />)
    view.rerender(<SurfaceGhost mood="done" still />)
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'done')
    expect(screen.getByTestId('desktop-agent-ghost-poses').querySelectorAll('img')).toHaveLength(1)
  })
})

describe('OrbRing', () => {
  it('is hidden from a screen reader, takes no press, and draws nothing for none', () => {
    const view = render(<OrbRing ring="working" still={false} />)
    const ring = screen.getByTestId('desktop-agent-ring')
    expect(ring).toHaveAttribute('aria-hidden', 'true')
    expect(ring).toHaveAttribute('data-ring', 'working')
    expect(ring).toHaveClass('pointer-events-none')
    // Lucide's circle, never a hand-drawn one; the done ring starts open.
    expect(ring).toHaveClass('lucide-circle')
    expect(ring).toHaveAttribute('stroke-dashoffset', '0')
    view.rerender(<OrbRing ring="done" still={false} />)
    expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('stroke-dashoffset', '60.74')
    view.rerender(<OrbRing ring="none" still={false} />)
    expect(screen.queryByTestId('desktop-agent-ring')).toBeNull()
  })

  it('takes its still form under reduced motion', () => {
    render(<OrbRing ring="sending" still />)
    expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-still', 'true')
  })

  it('hears the voice as a width from 2 to 4 pt', () => {
    expect(hearingWidth(0)).toBe(2)
    expect(hearingWidth(0.5)).toBe(3)
    expect(hearingWidth(4)).toBe(4)
    render(<OrbRing ring="hearing" level={0.5} still={false} />)
    expect(screen.getByTestId('desktop-agent-ring').style.getPropertyValue('--da-ring-w')).toBe('3px')
  })
})

describe('TakeHeard', () => {
  beforeEach(() => {
    motion.reduced = false
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
    vi.setSystemTime(new Date('2026-01-01T12:00:00Z'))
  })
  afterEach(() => { vi.useRealTimers() })

  /** When words kept now go. */
  const kept = () => Date.now() + FOLLOW_UP_MS

  it('says Not sent in words before Send, as its status, and its line starts again with each hold', () => {
    const first8 = kept()
    const view = render(<TakeHeard words="did you see the game" until={first8} onTake={() => {}} />)
    const held = screen.getByTestId('desktop-agent-take-heard-held')
    expect(held).toHaveTextContent(i18nT('desktopAgent.panel.not_sent'))
    expect(held).not.toHaveClass('sr-only')
    expect(held).toHaveAttribute('role', 'status')
    // What becomes of them is in its name and its tooltip.
    expect(held).toHaveAccessibleName(i18nT('desktopAgent.panel.not_sent_dropped'))
    expect(held).toHaveAttribute('title', i18nT('desktopAgent.panel.not_sent_dropped'))
    expect(screen.getByTestId('desktop-agent-take-heard-left')).toHaveTextContent('Discarded in 8s')
    expect(screen.getByTestId('desktop-agent-take-heard')).toHaveAccessibleName('Send “did you see the game”')
    const first = screen.getByTestId('desktop-agent-take-heard-expiry')
    view.rerender(<TakeHeard words="did you see the game" until={first8} onTake={() => {}} />)
    expect(screen.getByTestId('desktop-agent-take-heard-expiry')).toBe(first)
    view.rerender(<TakeHeard words="did you see the game" until={first8 + 1} onTake={() => {}} />)
    expect(screen.getByTestId('desktop-agent-take-heard-expiry')).not.toBe(first)
  })

  it('under reduced motion draws no line and shows Not sent as words before Send, as its status still', () => {
    motion.reduced = true
    render(<TakeHeard words="did you see the game" until={kept()} onTake={() => {}} />)
    expect(screen.queryByTestId('desktop-agent-take-heard-expiry')).toBeNull()
    const held = screen.getByTestId('desktop-agent-take-heard-held')
    expect(held).toHaveTextContent(i18nT('desktopAgent.panel.not_sent'))
    expect(held).not.toHaveClass('sr-only')
    expect(held).toHaveAttribute('role', 'status')
    // Shown before the button, and never part of its name: the name stays the action.
    const take = screen.getByTestId('desktop-agent-take-heard')
    expect(held.compareDocumentPosition(take) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(take).toHaveAccessibleName('Send “did you see the game”')
  })

  it.each([false, true])('says that they go away and when, from the whole time with each hold, and none of it aloud (reduced motion: %s)', reduced => {
    motion.reduced = reduced
    const view = render(<TakeHeard words="did you see the game" until={kept()} onTake={() => {}} />)
    const left = () => screen.getByTestId('desktop-agent-take-heard-left')
    expect(left()).toHaveTextContent('Discarded in 8s')
    expect(left()).toHaveAttribute('aria-hidden', 'true')
    for (let second = 0; second < 3; second += 1) act(() => { vi.advanceTimersByTime(1000) })
    expect(left()).toHaveTextContent('Discarded in 5s')
    view.rerender(<TakeHeard words="the other one" until={kept()} onTake={() => {}} />)
    expect(left()).toHaveTextContent('Discarded in 8s')
    for (let second = 0; second < 12; second += 1) act(() => { vi.advanceTimersByTime(1000) })
    expect(left()).toHaveTextContent('Discarded in 1s')
  })

  it.each([[8_000, '8s'], [7_001, '8s'], [7_000, '7s'], [4_600, '5s'], [900, '1s'], [0, '1s']])('drawn anew with %s ms left, as on another face, goes on from there: %s', (ms, shown) => {
    const until = kept()
    act(() => { vi.advanceTimersByTime(FOLLOW_UP_MS - ms) })
    render(<TakeHeard words="did you see the game" until={until} onTake={() => {}} />)
    expect(screen.getByTestId('desktop-agent-take-heard-left')).toHaveTextContent(`Discarded in ${shown}`)
    // Words that are not new do not come in again.
    expect(screen.getByTestId('desktop-agent-take-heard-words').style.opacity === '0').toBe(ms === FOLLOW_UP_MS)
    // The count is never more than the time left, a part of a second as a whole one.
    for (let left = ms; left > 1_000; left -= 250) {
      const says = Number.parseInt(screen.getByTestId('desktop-agent-take-heard-left').textContent!.replace(/\D+/g, ''), 10)
      expect(says).toBe(Math.ceil(left / 1_000))
      act(() => { vi.advanceTimersByTime(250) })
    }
  })
})
