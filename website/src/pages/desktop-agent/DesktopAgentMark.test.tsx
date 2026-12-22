/**
 * The run's mark (`DesktopAgentMark.tsx`): a press anywhere on the capsule opens
 * the island on its release, when the press began on the capsule, so a click
 * the browser drops (what was under the pointer changed between the press and
 * the release) still opens it; Stop, Resume and Send what you said take their
 * own presses; and the face the surface leaves, fading over the capsule, never
 * takes the press. The mark inside the whole panel is `DesktopAgentPage.test.tsx`'s.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import DesktopAgentSurface from './DesktopAgentSurface'
import { SurfaceGhost } from './DesktopAgentGhost'
import { Mark, useCapsulePress, type CapsulePress } from './DesktopAgentMark'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'
import type { IslandFit } from './useIslandWindow'
import type { IslandView, IslandViewState } from './useIslandView'

let expand: ReturnType<typeof vi.fn<() => void>>
let stop: ReturnType<typeof vi.fn<() => Promise<void>>>
let resume: ReturnType<typeof vi.fn<() => Promise<void>>>

type HandsFreeFace = { holding: boolean; heard?: string | null; takeHeard: () => boolean }
const panelFor = (run: 'running' | 'paused', handsFree: HandsFreeFace = { holding: false, takeHeard: () => false }): DesktopAgentPanel =>
  ({ live: true, run, stopping: false, stop, resume, handsFree }) as unknown as DesktopAgentPanel
const viewWith = (caption: string): IslandViewState =>
  ({ view: 'mark', expanded: false, ending: null, fading: false, caption, expand, collapse: () => {} }) as IslandViewState

function MarkAt({ caption, run = 'running', mood = 'working', press, handsFree }: { caption: string; run?: 'running' | 'paused'; mood?: 'working' | 'paused'; press?: CapsulePress; handsFree?: HandsFreeFace }) {
  const own = useCapsulePress(expand)
  return <Mark panel={panelFor(run, handsFree)} view={viewWith(caption)} mood={mood} still press={press ?? own} />
}

/** A primary press on *el*, released on *to* (the same element unless named), with no `click`: the browser's when it drops one. */
const pressDown = (el: Element) => fireEvent.pointerDown(el, { pointerId: 1, button: 0 })
const release = (el: Element) => fireEvent.pointerUp(el, { pointerId: 1, button: 0 })

beforeEach(() => {
  expand = vi.fn()
  stop = vi.fn(async () => {})
  resume = vi.fn(async () => {})
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Mark: a press on the capsule', () => {
  it('opens the island on the release, on the word, on the caption or on the room between them, with no click', () => {
    render(<MarkAt caption="Look at Calculator" />)
    for (const id of ['desktop-agent-chip-word', 'desktop-agent-caption', 'desktop-agent-mark-face', 'desktop-agent-chip']) {
      const el = screen.getByTestId(id)
      pressDown(el)
      expect(expand).not.toHaveBeenCalled()
      release(el)
      expect(expand).toHaveBeenCalledTimes(1)
      expand.mockClear()
    }
  })

  it('the caption and the word change between the press and the release, and the island still opens', () => {
    const view = render(<MarkAt caption="Look at Calculator" />)
    pressDown(screen.getByTestId('desktop-agent-chip-word'))
    view.rerender(<MarkAt caption="Click in Calculator, then type the second number" run="paused" mood="paused" />)
    release(screen.getByTestId('desktop-agent-caption'))
    expect(expand).toHaveBeenCalledTimes(1)
  })

  it('a caption that goes away between the press and the release still opens it', async () => {
    const view = render(<MarkAt caption="Look at Calculator" />)
    pressDown(screen.getByTestId('desktop-agent-caption'))
    view.rerender(<MarkAt caption="" />)
    await act(async () => { await Promise.resolve() })
    release(screen.getByTestId('desktop-agent-mark-face'))
    expect(expand).toHaveBeenCalledTimes(1)
  })

  it('a press whose caption left before the release opens it wherever the release lands', async () => {
    const view = render(<div data-testid="around"><MarkAt caption="Look at Calculator" /></div>)
    pressDown(screen.getByTestId('desktop-agent-caption'))
    view.rerender(<div data-testid="around"><MarkAt caption="" /></div>)
    // The caption's exit is over: it left the capsule.
    await act(async () => { await Promise.resolve() })
    expect(screen.queryByTestId('desktop-agent-caption')).toBeNull()
    // The capsule is shorter now: the release lands on what was under the caption.
    release(screen.getByTestId('around'))
    expect(expand).toHaveBeenCalledTimes(1)
    // One release, one open: the press is over.
    release(screen.getByTestId('around'))
    expect(expand).toHaveBeenCalledTimes(1)
  })

  it('holds the caption inside the two-line clamp with the box\'s room outside it', () => {
    render(<MarkAt caption="Look at Calculator" />)
    const caption = screen.getByTestId('desktop-agent-caption')
    expect(caption).toHaveClass('line-clamp-2')
    for (const room of ['pb-3', 'px-4', '-mt-1']) {
      expect(caption).not.toHaveClass(room)
      expect(caption.parentElement).toHaveClass(room)
    }
  })

  it('Stop and Resume take their own presses and never open it', () => {
    render(<MarkAt caption="" run="paused" mood="paused" />)
    for (const id of ['desktop-agent-stop', 'desktop-agent-resume']) {
      const el = screen.getByTestId(id)
      pressDown(el)
      release(el)
      fireEvent.click(el)
    }
    expect(stop).toHaveBeenCalledTimes(1)
    expect(resume).toHaveBeenCalledTimes(1)
    expect(expand).not.toHaveBeenCalled()
  })

  it('a release with no press on the capsule, another button, another pointer or a cancelled press opens nothing', () => {
    render(<MarkAt caption="Look at Calculator" />)
    const word = screen.getByTestId('desktop-agent-chip-word')
    release(word)
    fireEvent.pointerDown(word, { pointerId: 1, button: 2 })
    fireEvent.pointerUp(word, { pointerId: 1, button: 2 })
    fireEvent.pointerDown(word, { pointerId: 1, button: 0 })
    fireEvent.pointerUp(word, { pointerId: 2, button: 0 })
    pressDown(word)
    fireEvent.pointerCancel(word, { pointerId: 1 })
    release(word)
    expect(expand).not.toHaveBeenCalled()
  })
})

describe('Mark: Send with the kept words while a hands-free utterance waits for a press', () => {
  it('is one control in the ghost\'s place, named by Send and the words it sends; its press takes them and opens nothing', () => {
    const takeHeard = vi.fn(() => true)
    render(<MarkAt caption="Look at Calculator" handsFree={{ holding: true, heard: 'did you see the game', takeHeard }} />)
    expect(screen.queryByTestId('desktop-agent-mark')).toBeNull()
    const take = screen.getByTestId('desktop-agent-take-heard')
    expect(take).toHaveAccessibleName('Send “did you see the game”')
    expect(take).toHaveTextContent('Send “did you see the game”')
    // The row holds the same controls as with the ghost: this one, and Stop.
    expect(screen.getAllByRole('button').map(b => b.dataset.testid)).toEqual(['desktop-agent-take-heard', 'desktop-agent-stop'])
    pressDown(take)
    release(take)
    fireEvent.click(take)
    expect(takeHeard).toHaveBeenCalledTimes(1)
    expect(expand).not.toHaveBeenCalled()
  })

  it('is the ghost that opens the island when nothing waits', () => {
    const takeHeard = vi.fn(() => true)
    render(<MarkAt caption="Look at Calculator" handsFree={{ holding: false, takeHeard }} />)
    expect(screen.queryByTestId('desktop-agent-take-heard')).toBeNull()
    fireEvent.click(screen.getByTestId('desktop-agent-mark'))
    expect(takeHeard).not.toHaveBeenCalled()
    expect(expand).toHaveBeenCalled()
  })
})

describe('Mark: with the ghost and the face the surface left over it', () => {
  const box = { width: 160, height: 80 }
  const fitFor = (held: boolean): IslandFit => ({ box, held, clamp: null, contentRef: () => {}, settled: () => {}, check: () => ({ held, clamp: null, box }) })
  /** The capsule and the surface share one press, as on the panel's page. */
  function OnSurface({ face, held = false }: { face: IslandView; held?: boolean }) {
    const press = useCapsulePress(expand)
    return (
      <DesktopAgentSurface face={face} fit={fitFor(held)} still={false} ghost={<SurfaceGhost mood="working" still={false} float />} coverPress={{ mark: press.onPointerDown }}>
        {face === 'mark' ? <MarkAt caption="Look at Calculator" press={press} /> : (
          <div className="pointer-events-auto" data-testid="island-face"><button type="button">Allow</button></div>
        )}
      </DesktopAgentSurface>
    )
  }

  beforeEach(() => {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(() => ({
      width: 480, height: 200, x: 0, y: 0, top: 0, left: 0, right: 480, bottom: 200, toJSON: () => ({}),
    }) as DOMRect)
  })

  it('neither takes a press, and a press on the capsule opens the island', () => {
    const view = render(<OnSurface face="island" />)
    view.rerender(<OnSurface face="mark" />)
    const copy = screen.getByTestId('desktop-agent-leaving').firstElementChild as HTMLElement
    expect(copy).not.toBeNull()
    expect(copy).toHaveAttribute('inert')
    for (const node of [copy, ...copy.querySelectorAll<HTMLElement>('*')]) expect(node.style.pointerEvents).toBe('none')
    // The ghost's art sits over the capsule's own ghost button, and lets every press through to it.
    expect(screen.getByTestId('desktop-agent-ghost-spot')).toHaveClass('pointer-events-none')
    const word = screen.getByTestId('desktop-agent-chip-word')
    pressDown(word)
    release(word)
    expect(expand).toHaveBeenCalledTimes(1)
    const button = screen.getByTestId('desktop-agent-mark')
    pressDown(button)
    release(button)
    expect(expand).toHaveBeenCalledTimes(2)
  })

  it('a press on the copy of the capsule over a face that waits for room opens the island', () => {
    const view = render(<OnSurface face="mark" />)
    // A card came: the island waits for the window under the capsule's copy.
    view.rerender(<OnSurface face="island" held />)
    const layer = screen.getByTestId('desktop-agent-leaving')
    expect(layer.style.pointerEvents).toBe('auto')
    pressDown(layer)
    expect(expand).not.toHaveBeenCalled()
    release(layer)
    expect(expand).toHaveBeenCalledTimes(1)
  })

  it('a press on the capsule released after it changed to another face still opens the island', () => {
    const view = render(<OnSurface face="mark" />)
    pressDown(screen.getByTestId('desktop-agent-chip-word'))
    view.rerender(<OnSurface face="island" held />)
    expect(screen.queryByTestId('desktop-agent-mark-face')).toBeNull()
    release(screen.getByTestId('desktop-agent-leaving'))
    expect(expand).toHaveBeenCalledTimes(1)
  })

  it('a press on a copy of another face opens nothing', () => {
    const view = render(<OnSurface face="island" />)
    view.rerender(<OnSurface face="mark" held />)
    const layer = screen.getByTestId('desktop-agent-leaving')
    expect(layer.style.pointerEvents).toBe('auto')
    pressDown(layer)
    release(layer)
    expect(expand).not.toHaveBeenCalled()
  })
})
