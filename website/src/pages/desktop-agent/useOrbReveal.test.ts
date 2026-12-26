/**
 * The working face's reveal (`useOrbReveal`, `Mark` in `DesktopAgentOrb.tsx`):
 * REVEAL_IN_MS of hover in and REVEAL_OUT_MS out; a Tab into the face reveals
 * it at once and focus leaving hides it, while a focus a program gives, or a
 * press gives, reveals nothing; the hook never moves the focus; and the
 * reveal adds the newest step's words after Stop on a working face only,
 * never a control, so Stop keeps its box and the face holds Stop and the orb
 * alone. The page's wiring is `DesktopAgentPage.orb.test.tsx`'s.
 */
import { createElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { i18nT } from '../../i18n/t'
import { Mark, useCapsulePress } from './DesktopAgentOrb'
import { REVEAL_IN_MS, REVEAL_OUT_MS, useOrbReveal } from './useOrbReveal'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'
import type { IslandViewState } from './useIslandView'

/** A face around two controls, with a control outside it. */
function Face({ enabled = true, anyFocus }: { enabled?: boolean; anyFocus?: boolean }) {
  const reveal = useOrbReveal(enabled, anyFocus)
  return createElement(
    'div',
    null,
    createElement(
      'div',
      { 'data-testid': 'face', 'data-shown': reveal.shown ? 'true' : 'false', ...reveal.handlers },
      createElement('button', { type: 'button', 'data-testid': 'first' }, 'Stop'),
      createElement('button', { type: 'button', 'data-testid': 'second' }, 'Steps'),
    ),
    createElement('button', { type: 'button', 'data-testid': 'outside' }, 'Elsewhere'),
  )
}

const face = () => screen.getByTestId('face')
const shown = () => face().dataset.shown === 'true'
const wait = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })
const enter = (pointerType = 'mouse') => fireEvent.pointerEnter(face(), { pointerType })
const leave = () => fireEvent.pointerLeave(face(), { pointerType: 'mouse' })
const tab = () => fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Tab', code: 'Tab' })
const focusOn = (id: string) => act(() => { screen.getByTestId(id).focus() })

describe('useOrbReveal: the pointer', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('reveals REVEAL_IN_MS after the pointer comes onto the face, and hides REVEAL_OUT_MS after it leaves', () => {
    expect(REVEAL_IN_MS).toBe(120)
    expect(REVEAL_OUT_MS).toBe(450)
    render(createElement(Face))
    enter()
    wait(REVEAL_IN_MS - 1)
    expect(shown()).toBe(false)
    wait(1)
    expect(shown()).toBe(true)
    leave()
    wait(REVEAL_OUT_MS - 1)
    expect(shown()).toBe(true)
    wait(1)
    expect(shown()).toBe(false)
  })

  it('a pointer that passes over the face in under REVEAL_IN_MS reveals nothing', () => {
    render(createElement(Face))
    enter()
    wait(REVEAL_IN_MS - 20)
    leave()
    wait(REVEAL_IN_MS + REVEAL_OUT_MS)
    expect(shown()).toBe(false)
  })

  it('a pointer that comes back before REVEAL_OUT_MS keeps the reveal', () => {
    render(createElement(Face))
    enter()
    wait(REVEAL_IN_MS)
    leave()
    wait(REVEAL_OUT_MS - 50)
    enter()
    wait(REVEAL_OUT_MS)
    expect(shown()).toBe(true)
  })

  it('a touch is a press, never a hover', () => {
    render(createElement(Face))
    enter('touch')
    fireEvent.pointerMove(face(), { pointerType: 'touch' })
    wait(REVEAL_IN_MS * 2)
    expect(shown()).toBe(false)
  })

  it('a face that cannot reveal ignores the pointer, and a move reveals it once it can', () => {
    const view = render(createElement(Face, { enabled: false }))
    enter()
    wait(REVEAL_IN_MS * 2)
    expect(shown()).toBe(false)
    view.rerender(createElement(Face, { enabled: true }))
    expect(shown()).toBe(false)
    fireEvent.pointerMove(face(), { pointerType: 'mouse' })
    wait(REVEAL_IN_MS)
    expect(shown()).toBe(true)
  })

  it('a face that stops being able to reveal hides at once and forgets the pointer', () => {
    const view = render(createElement(Face))
    enter()
    wait(REVEAL_IN_MS)
    expect(shown()).toBe(true)
    view.rerender(createElement(Face, { enabled: false }))
    expect(shown()).toBe(false)
    view.rerender(createElement(Face, { enabled: true }))
    wait(REVEAL_IN_MS * 2)
    expect(shown()).toBe(false)
  })

  it('a pointer that left before the face could reveal leaves no reveal waiting', () => {
    const view = render(createElement(Face))
    enter()
    view.rerender(createElement(Face, { enabled: false }))
    wait(REVEAL_IN_MS)
    view.rerender(createElement(Face, { enabled: true }))
    expect(shown()).toBe(false)
  })
})

describe('useOrbReveal: the keyboard', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('a Tab into the face reveals it at once, Tab inside keeps it, and focus leaving hides it at once', () => {
    render(createElement(Face))
    tab()
    focusOn('first')
    expect(shown()).toBe(true)
    tab()
    focusOn('second')
    expect(shown()).toBe(true)
    tab()
    focusOn('outside')
    expect(shown()).toBe(false)
  })

  it('a focus a program gives reveals nothing, before a Tab or once the Tab\'s task is over', () => {
    render(createElement(Face))
    focusOn('first')
    expect(shown()).toBe(false)
    focusOn('outside')
    tab()
    wait(0)
    focusOn('second')
    expect(shown()).toBe(false)
  })

  it('a focus after a press or another key reveals nothing', () => {
    render(createElement(Face))
    tab()
    fireEvent.pointerDown(screen.getByTestId('first'), { pointerType: 'mouse' })
    focusOn('first')
    expect(shown()).toBe(false)
    focusOn('outside')
    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Enter', code: 'Enter' })
    focusOn('second')
    expect(shown()).toBe(false)
  })

  it('a Tab that takes the focus out of the page reveals the face where the shell brings it back, until the key comes up', () => {
    render(createElement(Face))
    tab()
    focusOn('first')
    expect(shown()).toBe(true)
    // Shift+Tab before the first stop: nothing in the page holds the focus.
    tab()
    act(() => { screen.getByTestId('first').blur() })
    expect(shown()).toBe(false)
    // In a later task the shell brings the focus back to the last stop.
    wait(4)
    focusOn('second')
    expect(shown()).toBe(true)
    // Once the key is up, a focus a program gives reveals nothing.
    fireEvent.keyUp(document.activeElement ?? document.body, { key: 'Tab', code: 'Tab' })
    focusOn('outside')
    focusOn('first')
    expect(shown()).toBe(false)
  })

  it('a hover-revealed face keeps the reveal while the keyboard is inside, after the pointer left', () => {
    render(createElement(Face))
    enter()
    wait(REVEAL_IN_MS)
    tab()
    focusOn('first')
    leave()
    wait(REVEAL_OUT_MS)
    expect(shown()).toBe(true)
  })

  it('with anyFocus a focus reveals however it came, and leaving hides it', () => {
    render(createElement(Face, { anyFocus: true }))
    focusOn('first')
    expect(shown()).toBe(true)
    focusOn('second')
    expect(shown()).toBe(true)
    focusOn('outside')
    expect(shown()).toBe(false)
  })

  it('never moves the focus', () => {
    render(createElement(Face))
    const before = document.activeElement
    enter()
    wait(REVEAL_IN_MS)
    expect(shown()).toBe(true)
    expect(document.activeElement).toBe(before)
  })
})

let expand: ReturnType<typeof vi.fn<() => void>>
let stop: ReturnType<typeof vi.fn<() => Promise<void>>>
let pause: ReturnType<typeof vi.fn<() => Promise<void>>>

interface RunCase { run?: 'running' | 'paused'; stopping?: boolean; sendingWords?: string; session?: boolean }
const panelFor = ({ run = 'running', stopping = false, sendingWords = '', session = false }: RunCase): DesktopAgentPanel =>
  ({ live: true, run, stopping, sending: sendingWords !== '', sendingWords, stop, pause, resume: async () => {}, stopListening: () => {}, stopReply: () => {}, speaking: false, listening: session, text: '', feed: { steps: [{}], reply: '' }, handsFree: { open: session, holding: false, level: 0, pulse: 0, takeHeard: () => false } }) as unknown as DesktopAgentPanel
const viewWith = (caption: string): IslandViewState =>
  ({ view: 'mark', expanded: false, ending: null, unread: null, fading: false, inView: true, caption, expand, collapse: () => {}, see: () => {}, hold: () => {} }) as unknown as IslandViewState

/** The working face, revealed or not. */
function WorkingFace({ revealed, caption = '', step = 'Click in Notes', still = false, ...run }: RunCase & { revealed: boolean; caption?: string; step?: string; still?: boolean }) {
  const press = useCapsulePress(expand)
  return createElement(Mark, { panel: panelFor(run), view: viewWith(caption), slot: 'stop', status: 'Working in Notes', step, stopping: run.stopping === true, still, press, revealed })
}

const row = () => screen.getByTestId('desktop-agent-chip')
const tabStops = () => screen.getAllByRole('button').map(b => b.dataset.testid)

describe('Mark: the reveal adds the step to the working face, never a control', () => {
  beforeEach(() => {
    expand = vi.fn()
    stop = vi.fn(async () => {})
    pause = vi.fn(async () => {})
  })

  it('the reveal never changes Stop\'s box: the same button, first in the row, at the row\'s fixed start', () => {
    const view = render(createElement(WorkingFace, { revealed: false }))
    const before = screen.getByTestId('desktop-agent-stop')
    const startClasses = ['flex', 'h-9', 'items-center', 'gap-2', 'pl-10']
    const stopClass = before.className
    expect(row().firstElementChild).toBe(before)
    for (const name of startClasses) expect(row()).toHaveClass(name)
    view.rerender(createElement(WorkingFace, { revealed: true }))
    const after = screen.getByTestId('desktop-agent-stop')
    expect(after).toBe(before)
    expect(after.className).toBe(stopClass)
    expect(row().firstElementChild).toBe(after)
    for (const name of startClasses) expect(row()).toHaveClass(name)
    // What the reveal adds, the words, comes after Stop; the chevron stays last.
    const parts = [...row().children]
    expect(parts.indexOf(screen.getByTestId('desktop-agent-open-cue'))).toBe(parts.length - 1)
    expect(row().contains(screen.getByTestId('desktop-agent-chip-word'))).toBe(true)
    expect(screen.queryByTestId('desktop-agent-pause')).toBeNull()
  })

  it('revealed, the face shows the newest step and the chevron, and keeps Stop then the orb as its only Tab stops', () => {
    const view = render(createElement(WorkingFace, { revealed: false }))
    expect(screen.getByTestId('desktop-agent-mark-face')).toHaveAttribute('data-revealed', 'false')
    expect(screen.queryByTestId('desktop-agent-pause')).toBeNull()
    expect(screen.queryByTestId('desktop-agent-chip-word')).toBeNull()
    // The chevron that says a press opens the run is there at rest too.
    expect(screen.getByTestId('desktop-agent-open-cue')).toHaveAttribute('aria-hidden', 'true')
    expect(tabStops()).toEqual(['desktop-agent-stop', 'desktop-agent-mark'])
    view.rerender(createElement(WorkingFace, { revealed: true }))
    expect(screen.getByTestId('desktop-agent-mark-face')).toHaveAttribute('data-revealed', 'true')
    const word = screen.getByTestId('desktop-agent-chip-word')
    expect(word).toHaveTextContent('Click in Notes')
    // Heard when the step landed; the status line says the state.
    expect(word).toHaveAttribute('aria-hidden', 'true')
    expect(screen.getByTestId('desktop-agent-open-cue')).toHaveAttribute('aria-hidden', 'true')
    expect(screen.queryByRole('button', { name: i18nT('desktopAgent.panel.pause') })).toBeNull()
    expect(tabStops()).toEqual(['desktop-agent-stop', 'desktop-agent-mark'])
  })

  it('with no step yet the revealed face shows the status words; a step\'s caption stays the caption', () => {
    const view = render(createElement(WorkingFace, { revealed: true, step: '' }))
    expect(screen.getByTestId('desktop-agent-chip-word')).toHaveTextContent('Working in Notes')
    view.rerender(createElement(WorkingFace, { revealed: true, caption: 'Look at Notes' }))
    expect(screen.getByTestId('desktop-agent-caption')).toHaveTextContent('Look at Notes')
    expect(screen.queryByTestId('desktop-agent-pause')).toBeNull()
  })

  it.each([
    ['paused', { run: 'paused' as const }],
    ['stopping', { stopping: true }],
    ['sending', { sendingWords: 'open Notes' }],
    ['with a session open', { session: true }],
  ])('%s, the face does not reveal', (_case, run) => {
    render(createElement(WorkingFace, { revealed: true, ...run }))
    expect(screen.getByTestId('desktop-agent-mark-face')).toHaveAttribute('data-revealed', 'false')
    expect(screen.queryByTestId('desktop-agent-pause')).toBeNull()
    // The face still opens the run, and says so.
    expect(screen.getByTestId('desktop-agent-open-cue')).toBeInTheDocument()
  })
})
