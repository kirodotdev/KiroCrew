/**
 * The one-row faces around the orb (`DesktopAgentOrb.tsx`): the orb is named
 * for what a press does on each face; Stop is the first tab stop on every
 * live face, a send on its way included, and the orb, where it is a button,
 * the last; what each row holds is `faceRuling.test.ts`'s table, and here how
 * it is drawn; a press
 * anywhere on a run's face opens the island on its release, when the press
 * began on the face, so a click the browser drops (what was under the
 * pointer changed between the press and the release) still opens it; Stop,
 * Resume and Send what you said take their own presses; and the face the
 * surface leaves, fading over the run's face, never takes the press. The
 * faces inside the whole panel are `DesktopAgentPage.test.tsx`'s.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { i18nT } from '../../i18n/t'
import { carryFocus } from '../../lib/quietFocusReturn'
import DesktopAgentSurface from './DesktopAgentSurface'
import { SurfaceGhost } from './DesktopAgentGhost'
import { IslandHead, Mark, RestOrb, useCapsulePress, type CapsulePress } from './DesktopAgentOrb'
import { PauseControl, SLOT_GLYPHS, SlotGlyph, StopButton } from './DesktopAgentSlot'
import type { OrbSlot } from './orbRuling'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'
import type { IslandFit } from './useIslandWindow'
import type { IslandEnding, IslandView, IslandViewState } from './useIslandView'

let expand: ReturnType<typeof vi.fn<() => void>>
let collapse: ReturnType<typeof vi.fn<() => void>>
let stop: ReturnType<typeof vi.fn<() => Promise<void>>>
let resume: ReturnType<typeof vi.fn<() => Promise<void>>>
let see: ReturnType<typeof vi.fn<() => void>>
let hold: ReturnType<typeof vi.fn<(on: boolean) => void>>
let startNew: ReturnType<typeof vi.fn<() => void>>

type HandsFreeFace = { holding: boolean; heard?: string | null; takeHeard: () => boolean; open?: boolean }
interface PanelCase { live?: boolean; run?: 'running' | 'paused' | 'idle'; stopping?: boolean; sendingWords?: string; handsFree?: HandsFreeFace }
const panelFor = ({ live = true, run = 'running', stopping = false, sendingWords = '', handsFree = { holding: false, takeHeard: () => false } }: PanelCase = {}): DesktopAgentPanel =>
  ({ live, run, stopping, sending: sendingWords !== '', sendingWords, stop, resume, pause: async () => {}, startNew, feed: { steps: [{}], reply: '' }, stopListening: () => {}, stopReply: () => {}, speaking: false, listening: handsFree.open === true, text: '', mode: 'voice', handsFree: { open: false, level: 0, pulse: 0, ...handsFree } }) as unknown as DesktopAgentPanel
const viewWith = (caption: string, ending: IslandEnding | null = null): IslandViewState =>
  ({ view: 'mark', expanded: false, ending, unread: ending, fading: false, inView: true, caption, expand, collapse: () => {}, see, hold }) as unknown as IslandViewState

function MarkAt({ caption, run = 'running', press, handsFree, ending = null, slot = 'none', still = true, sendingWords, stopping, revealed, alert }: { caption: string; run?: 'running' | 'paused'; press?: CapsulePress; handsFree?: HandsFreeFace; ending?: IslandEnding | null; slot?: OrbSlot; still?: boolean; sendingWords?: string; stopping?: boolean; revealed?: boolean; alert?: string }) {
  const own = useCapsulePress(expand)
  const panel = panelFor({ live: ending === null, run: ending === null ? run : 'idle', handsFree, sendingWords, stopping })
  return <Mark panel={panel} view={viewWith(caption, ending)} slot={slot} status="Working in Notes" step="Click in Notes" stopping={stopping === true} still={still} press={press ?? own} revealed={revealed} alert={alert} />
}

/** The opened run's head row. */
function HeadAt({ live = true, run = 'running', handsFree }: { live?: boolean; run?: 'running' | 'paused'; handsFree?: HandsFreeFace }) {
  const panel = panelFor({ live, run: live ? run : 'idle', handsFree })
  return <IslandHead panel={panel} view={{ ...viewWith(''), collapse }} slot={live ? 'none' : 'done'} status="Working in Notes" step="" stopping={false} control={<PauseControl panel={panel} />} />
}

/** A primary press on *el*, released on *to* (the same element unless named), with no `click`: the browser's when it drops one. */
const pressDown = (el: Element) => fireEvent.pointerDown(el, { pointerId: 1, button: 0 })
const release = (el: Element) => fireEvent.pointerUp(el, { pointerId: 1, button: 0 })
/** The face's tab stops, in order. */
const tabStops = () => screen.getAllByRole('button').map(b => b.dataset.testid)

beforeEach(() => {
  expand = vi.fn()
  collapse = vi.fn()
  stop = vi.fn(async () => {})
  resume = vi.fn(async () => {})
  see = vi.fn()
  hold = vi.fn()
  startNew = vi.fn()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('the orb: its name says what a press does', () => {
  it('at rest it is Ask Kiro Crew, and a press opens typing', () => {
    const open = vi.fn()
    render(<RestOrb panel={panelFor({ live: false, run: 'idle' })} revealed={false} onOpen={open} />)
    const orb = screen.getByTestId('desktop-agent-orb')
    expect(orb).toHaveAccessibleName(i18nT('desktopAgent.ask'))
    expect(orb).not.toHaveAttribute('aria-expanded')
    fireEvent.click(orb)
    expect(open).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['live', null],
    ['done', 'done'],
    ['stopped', 'stopped'],
    ['not done', 'not-done'],
  ] as const)('on a run\'s face (%s) it is Steps, closed, and a press opens the run', (_case, ending) => {
    render(<MarkAt caption="" ending={ending} slot={ending ? 'done' : 'stop'} />)
    const orb = screen.getByTestId('desktop-agent-mark')
    expect(orb).toHaveAccessibleName(i18nT('desktopAgent.panel.steps'))
    expect(orb).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(orb)
    expect(expand).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['between steps', {}],
    ['sending', { sendingWords: 'open Notes' }],
    ['paused', { run: 'paused' as const }],
    ['stopping', { stopping: true }],
    ['with a session open', { handsFree: { holding: false, takeHeard: () => false, open: true } }],
    ['done', { ending: 'done' as const, slot: 'done' as const }],
    ['done, with a reply', { ending: 'done' as const, slot: 'done' as const, caption: 'I added milk to your Groceries note.' }],
    ['stopped', { ending: 'stopped' as const, slot: 'stopped' as const }],
    ['not done', { ending: 'not-done' as const, slot: 'notdone' as const }],
  ])('on a run\'s face (%s), at rest, a chevron after the words says a press opens the run', (_case, props) => {
    render(<MarkAt caption="" still={false} {...props} />)
    expect(screen.getByTestId('desktop-agent-mark-face')).toHaveAttribute('data-revealed', 'false')
    const cue = screen.getByTestId('desktop-agent-open-cue')
    expect(cue).toHaveAttribute('aria-hidden', 'true')
    expect(screen.getByTestId('desktop-agent-chip').contains(cue)).toBe(true)
    // Not a control: the orb is still the face's one way in.
    expect(cue.closest('button')).toBeNull()
  })

  it('the orb at rest opens typing, not a run: no chevron', () => {
    render(<RestOrb panel={panelFor({ live: false, run: 'idle' })} revealed={false} onOpen={() => {}} />)
    expect(screen.queryByTestId('desktop-agent-open-cue')).toBeNull()
  })
})

describe('Mark: Stop is the first tab stop on every live face', () => {
  const keep: HandsFreeFace = { holding: true, heard: 'did you see the game', takeHeard: () => true, open: true }
  it.each([
    ['working between steps', {}, ['desktop-agent-stop', 'desktop-agent-mark']],
    ['working, with a step', { caption: 'Click in Notes' }, ['desktop-agent-stop', 'desktop-agent-mark']],
    ['sending', { sendingWords: 'open Notes' }, ['desktop-agent-stop', 'desktop-agent-mark']],
    ['paused', { run: 'paused' as const }, ['desktop-agent-stop', 'desktop-agent-resume', 'desktop-agent-mark']],
    ['stopping', { stopping: true }, ['desktop-agent-stop', 'desktop-agent-mark']],
    ['with a session open', { handsFree: { holding: false, takeHeard: () => false, open: true } }, ['desktop-agent-stop', 'desktop-agent-stop-listening']],
    ['with words kept', { handsFree: keep }, ['desktop-agent-stop', 'desktop-agent-stop-listening', 'desktop-agent-take-heard']],
    ['paused, with a session open', { run: 'paused' as const, handsFree: { holding: false, takeHeard: () => false, open: true } }, ['desktop-agent-stop', 'desktop-agent-resume', 'desktop-agent-stop-listening', 'desktop-agent-mark']],
    ['paused, with words kept', { run: 'paused' as const, handsFree: keep }, ['desktop-agent-stop', 'desktop-agent-resume', 'desktop-agent-stop-listening', 'desktop-agent-take-heard', 'desktop-agent-mark']],
    ['revealed: the step, and no Pause', { revealed: true }, ['desktop-agent-stop', 'desktop-agent-mark']],
  ])('%s', (_case, props, stops) => {
    render(<MarkAt caption="" {...props} />)
    expect(tabStops()).toEqual(stops)
  })

  it('sending, the words on their way show beside Stop in full until the send is answered, and Stop stops', () => {
    render(<MarkAt caption="" still={false} sendingWords="open Notes" />)
    const words = screen.getByTestId('desktop-agent-chip-word')
    expect(words).toHaveTextContent('open Notes')
    // No fade or slide of their own: while they hold the face's width they
    // show, and they leave with the surface's one motion.
    expect(words.style.opacity).toBe('')
    expect(words.style.transform).toBe('')
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    expect(stop).toHaveBeenCalledTimes(1)
    expect(expand).not.toHaveBeenCalled()
  })

  it('a Stop on its way keeps the slot\'s box, busy', () => {
    render(<MarkAt caption="" stopping />)
    const button = screen.getByTestId('desktop-agent-stop')
    expect(button).toHaveAttribute('data-stop-busy', 'true')
    expect(button).toHaveAttribute('aria-busy', 'true')
    expect(button).toHaveClass('h-6')
    // The spinner takes the square's place; the word stays.
    expect(button.querySelector('.lucide-square')).toBeNull()
    expect(within(button).getByTestId('desktop-agent-stop-word')).toHaveTextContent('Stop')
    // The spinner in the square's place is lucide's, never a hand-drawn one.
    expect(button.querySelector('svg')).toHaveClass('lucide-loader-circle', 'animate-spin', 'motion-reduce:animate-none')
    expect(screen.getByTestId('desktop-agent-chip-word')).toHaveTextContent(i18nT('desktopAgent.panel.status_stopping'))
  })

  it('between steps the face is the orb and Stop alone; under reduced motion the state word shows', () => {
    const view = render(<MarkAt caption="" still={false} />)
    expect(screen.queryByTestId('desktop-agent-chip-word')).toBeNull()
    view.rerender(<MarkAt caption="" still />)
    expect(screen.getByTestId('desktop-agent-chip-word')).toHaveTextContent('Working in Notes')
  })

  it('paused, it reads Paused and the step, with Resume at the far end', () => {
    render(<MarkAt caption="" run="paused" />)
    expect(screen.getByTestId('desktop-agent-chip-word')).toHaveTextContent('Paused · Click in Notes')
  })

  it('paused, Stop says its word beside Resume, as on a card\'s head row', () => {
    render(<MarkAt caption="" run="paused" />)
    const stop = screen.getByTestId('desktop-agent-stop')
    expect(within(stop).getByTestId('desktop-agent-stop-word')).toHaveTextContent(/^Stop$/)
    expect(stop).not.toHaveClass('w-6')
    expect(screen.getByTestId('desktop-agent-resume')).toHaveTextContent(i18nT('desktopAgent.panel.resume'))
  })

  it('paused, the step shows in full or not at all: never a step cut short of its object', () => {
    render(<MarkAt caption="" run="paused" />)
    const words = screen.getByTestId('desktop-agent-chip-word')
    // One line tall: what the row has no room for wraps out of sight.
    expect(words).toHaveClass('h-4.5', 'leading-4.5', 'overflow-hidden', 'whitespace-normal')
    expect(words.className).not.toMatch(/truncate|ellipsis|nowrap/)
    // The dot and the whole step are one box that does not break, so with no
    // room for all of it the face says Paused alone.
    const step = screen.getByTestId('desktop-agent-paused-step')
    expect(step).toHaveClass('inline-block', 'whitespace-nowrap')
    expect(step.textContent).toBe('·\u00a0Click in Notes')
    expect(words.textContent).toBe('Paused ·\u00a0Click in Notes')
  })

  it('paused, a step that would start a line of its own is left out, so the words are as wide as Paused', () => {
    // Laid out, the step's box starts on the second line, under Paused.
    const rects = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      const top = this.dataset.testid === 'desktop-agent-paused-step' ? 18 : 0
      return { top, bottom: top + 16, left: 0, right: 40, width: 40, height: 16, x: 0, y: top, toJSON: () => ({}) } as DOMRect
    })
    onTestFinished(() => rects.mockRestore())
    render(<MarkAt caption="" run="paused" />)
    expect(screen.queryByTestId('desktop-agent-paused-step')).toBeNull()
    expect(screen.getByTestId('desktop-agent-chip-word').textContent).toBe(i18nT('desktopAgent.panel.status_paused'))
  })
})

describe('Mark: Stop and the voice\'s stop, on one row and on two', () => {
  const keep: HandsFreeFace = { holding: true, heard: 'did you see the game', takeHeard: () => true, open: true }
  const open: HandsFreeFace = { holding: false, takeHeard: () => false, open: true }
  const chip = () => screen.getByTestId('desktop-agent-chip')
  const bar = () => screen.getByTestId('desktop-agent-voice-bar')

  it.each([
    ['running', 'running' as const],
    ['paused', 'paused' as const],
  ])('%s, words kept take a row of their own, the face\'s widest; the rows above it are as they were', (_case, run) => {
    const view = render(<MarkAt caption="" run={run} handsFree={open} />)
    const above = tabStops()
    view.rerender(<MarkAt caption="" run={run} handsFree={keep} />)
    expect(tabStops().filter(id => id !== 'desktop-agent-take-heard')).toEqual(above)
    const row = screen.getByTestId('desktop-agent-kept-row')
    expect(row).toHaveClass('w-85', 'max-w-full')
    expect(screen.getByTestId('desktop-agent-mark-face')).toHaveClass('w-85')
    expect(within(row).getByTestId('desktop-agent-take-heard-held')).toHaveTextContent('Not sent')
    const words = within(row).getByTestId('desktop-agent-take-heard-words')
    expect(words).toHaveTextContent('Send “did you see the game”')
    // As many lines as 60 full-width characters take, never one cut short.
    expect(words).toHaveClass('line-clamp-4')
    expect(words).not.toHaveClass('truncate')
    // The voice's stop says its name, on the row above.
    const stop = screen.getByTestId('desktop-agent-stop-listening')
    expect(row).not.toContainElement(stop)
    expect(within(stop).getByTestId('desktop-agent-stop-name')).toHaveTextContent('Stop listening')
    expect(stop).toHaveAccessibleName('Stop listening')
    expect(stop).toHaveAttribute('title', 'Stop listening')
  })

  it.each([
    ['done', 'done', 'done', 'It is 4.'],
    ['not done', 'not-done', 'notdone', ''],
    ['stopped', 'stopped', 'stopped', ''],
  ] as const)('on an ended run (%s), kept words show under how it ended', (_case, ending, slot, caption) => {
    render(<MarkAt caption={caption} ending={ending} slot={slot} handsFree={keep} />)
    expect(screen.getByTestId('desktop-agent-slot')).toHaveAttribute('data-desktop-agent-slot', slot)
    expect(within(screen.getByTestId('desktop-agent-kept-row')).getByTestId('desktop-agent-take-heard')).toBeInTheDocument()
    expect(within(bar()).getByTestId('desktop-agent-stop-listening')).toBeInTheDocument()
  })

  it('paused while the session listens: Stop and Resume say their words, and Stop listening has its own row with no level bars', () => {
    render(<MarkAt caption="" run="paused" handsFree={open} />)
    expect(within(chip()).getByTestId('desktop-agent-stop-word')).toHaveTextContent(/^Stop$/)
    expect(within(chip()).getByTestId('desktop-agent-resume')).toHaveTextContent('Resume')
    expect(within(bar()).getByTestId('desktop-agent-stop-name')).toHaveTextContent('Stop listening')
    expect(screen.queryByTestId('desktop-agent-bars')).toBeNull()
  })

  it('listening during a run, both stops share the row, and differ in name, tone, glyph and place', () => {
    render(<MarkAt caption="" handsFree={open} />)
    const stop = within(chip()).getByTestId('desktop-agent-stop')
    expect(within(stop).getByTestId('desktop-agent-stop-word')).toHaveTextContent('Stop')
    expect(stop).toHaveAccessibleName('Stop')
    expect(stop).toHaveAttribute('title', 'Stop')
    const listening = within(chip()).getByTestId('desktop-agent-stop-listening')
    expect(listening).toHaveAccessibleName('Stop listening')
    expect(within(listening).getByTestId('desktop-agent-stop-name')).toHaveTextContent('Stop listening')
    // The run's: the danger-edged button with a square, first, in the slot.
    expect(stop).toHaveClass('text-danger', 'border')
    expect(stop.querySelector('.lucide-square')).not.toBeNull()
    expect(chip().firstElementChild).toBe(stop)
    // The listening's: the accent capsule with a recorder's stop, last.
    expect(listening).toHaveClass('bg-accent-subtle')
    expect(listening.querySelector('[data-desktop-agent-glyph="circle-stop"]')).not.toBeNull()
    expect(chip().lastElementChild).toBe(listening)
    expect(within(chip()).getByTestId('desktop-agent-bars')).toBeInTheDocument()
    expect(screen.queryByTestId('desktop-agent-voice-bar')).toBeNull()
  })

  it('the words on their way win over a caption, and Stopping and Paused over both', () => {
    const view = render(<MarkAt caption="Click in Notes" sendingWords="open Mail" />)
    expect(screen.queryByTestId('desktop-agent-caption')).toBeNull()
    expect(screen.getByTestId('desktop-agent-chip-word')).toHaveTextContent('open Mail')
    view.rerender(<MarkAt caption="Click in Notes" sendingWords="open Mail" run="paused" />)
    expect(screen.getByTestId('desktop-agent-chip-word')).toHaveTextContent(/^Paused/)
    view.rerender(<MarkAt caption="Click in Notes" sendingWords="open Mail" run="paused" stopping />)
    expect(screen.getByTestId('desktop-agent-chip-word')).toHaveTextContent('Stopping')
    expect(screen.queryByTestId('desktop-agent-caption')).toBeNull()
  })
})

describe('a run\'s row holds two action buttons, and a paused one three', () => {
  // Two at most, the orb counted. A paused face is the one with three: Stop
  // is in view for the whole run, so it stays beside Resume.
  it.each([
    ['rest', () => <RestOrb panel={panelFor({ live: false, run: 'idle' })} revealed={false} onOpen={() => {}} />, 2],
    ['working', () => <MarkAt caption="" />, 2],
    ['working, with a step', () => <MarkAt caption="Click in Notes" />, 2],
    ['working, revealed', () => <MarkAt caption="" revealed />, 2],
    ['sending', () => <MarkAt caption="" sendingWords="open Notes" />, 2],
    ['paused', () => <MarkAt caption="" run="paused" />, 3],
    ['stopping', () => <MarkAt caption="" stopping />, 2],
    ['done', () => <MarkAt caption="" ending="done" slot="done" />, 2],
    ['done, with a reply', () => <MarkAt caption="I added milk." ending="done" slot="done" />, 2],
    ['stopped', () => <MarkAt caption="" ending="stopped" slot="stopped" />, 2],
    ['not done', () => <MarkAt caption="Type in Notes" ending="not-done" slot="notdone" />, 2],
  ] as const)('the compact row holds at most two controls, the orb counted, and a paused face three: %s', (face, draw, most) => {
    render(draw())
    const ids = screen.getAllByRole('button').map(b => b.dataset.testid)
    expect(ids.length).toBeLessThanOrEqual(most)
    if (face === 'paused') expect(ids).toEqual(['desktop-agent-stop', 'desktop-agent-resume', 'desktop-agent-mark'])
  })

  it.each([
    ['not done', 'not-done', 'notdone'],
    ['done', 'done', 'done'],
  ] as const)('an error at the end shows under a %s face in an ErrorNotice, never in its words, and adds no control of its own', (_face, ending, slot) => {
    const alert = 'That did not go through. Try again.'
    render(<MarkAt caption="" ending={ending} slot={slot} alert={alert} />)
    const line = screen.getByTestId('desktop-agent-ending-error')
    expect(line).toHaveAttribute('role', 'alert')
    expect(line).toHaveTextContent(alert)
    expect(within(line).getByText(alert)).toHaveAttribute('title', alert)
    // As many lines as the reply over it.
    expect(within(line).getByText(alert)).toHaveClass('line-clamp-3')
    expect(screen.getByTestId('desktop-agent-chip')).not.toHaveTextContent(alert)
    // The error adds none: a not done face has its way to hide, after the orb.
    expect(tabStops()).toEqual(ending === 'not-done' ? ['desktop-agent-mark', 'desktop-agent-hide'] : ['desktop-agent-mark'])
  })

  it('a live face shows no error line: the opened run holds the error', () => {
    render(<MarkAt caption="" alert="That did not go through. Try again." />)
    expect(screen.queryByTestId('desktop-agent-ending-error')).toBeNull()
  })

  it('the opened run says how to close it: the chevron pointing up, on a row that is the orb\'s own button from end to end', () => {
    render(<HeadAt />)
    const row = screen.getByTestId('desktop-agent-run-row')
    const cue = within(row).getByTestId('desktop-agent-open-cue')
    expect(cue).toHaveClass('lucide-chevron-up')
    expect(cue).toHaveAttribute('aria-hidden', 'true')
    fireEvent.click(within(row).getByTestId('desktop-agent-pause'))
    fireEvent.click(within(row).getByTestId('desktop-agent-stop'))
    expect(collapse).not.toHaveBeenCalled()
    const orb = within(row).getByTestId('desktop-agent-collapse')
    expect(orb.tagName).toBe('BUTTON')
    expect(orb).toHaveClass('size-full', '-z-10')
    expect(row).toHaveClass('relative', 'isolate')
    expect(row.onclick).toBeNull()
    // The words and the chevron over it let the pointer through to it.
    for (const over of [cue, screen.getByTestId('desktop-agent-now')]) expect(over).toHaveClass('pointer-events-none')
    fireEvent.click(orb, { detail: 1 })
    expect(collapse).toHaveBeenCalledTimes(1)
    // The second click of the double-click that opened the run closes nothing.
    fireEvent.click(orb, { detail: 2 })
    expect(collapse).toHaveBeenCalledTimes(1)
    // A key's click has no count.
    fireEvent.click(orb, { detail: 0 })
    expect(collapse).toHaveBeenCalledTimes(2)
  })

  it('New on an opened run that is over leaves the run, and does not only close it', () => {
    render(<HeadAt live={false} />)
    fireEvent.click(screen.getByTestId('desktop-agent-new'), { detail: 1 })
    expect(startNew).toHaveBeenCalledTimes(1)
    expect(collapse).not.toHaveBeenCalled()
  })

  it('an opened run that is over keeps New and the orb, and kept words have the row under it', () => {
    render(<HeadAt live={false} handsFree={{ holding: true, heard: 'did you see the game', takeHeard: () => true, open: true }} />)
    expect(tabStops()).toEqual(['desktop-agent-new', 'desktop-agent-collapse', 'desktop-agent-take-heard'])
  })
})

describe('Mark: an ending', () => {
  it('done with a reply: the check in the slot and up to three lines of the reply', () => {
    render(<MarkAt caption="I added milk to your Groceries note." ending="done" slot="done" />)
    expect(screen.getByTestId('desktop-agent-slot')).toHaveAttribute('data-desktop-agent-slot', 'done')
    expect(screen.getByTestId('desktop-agent-caption')).toHaveClass('line-clamp-3')
    expect(screen.queryByTestId('desktop-agent-stop')).toBeNull()
  })

  it('not done with a reason: the reason reads in full, up to three lines, as a reply does', () => {
    render(<MarkAt caption="I could not add milk: the checklist in Groceries is locked by another editor." ending="not-done" slot="notdone" />)
    const caption = screen.getByTestId('desktop-agent-caption')
    expect(caption).toHaveTextContent('· I could not add milk: the checklist in Groceries is locked by another editor.')
    expect(caption.closest('.line-clamp-3')).not.toBeNull()
    expect(caption.closest('.truncate')).toBeNull()
    expect(screen.getByTestId('desktop-agent-chip-word')).toHaveTextContent('Not done')
  })

  it('not done: the slot draws the warning triangle, never a cross that reads as a close button, and the word stays its name', () => {
    render(<MarkAt caption="Type in Notes" ending="not-done" slot="notdone" />)
    const slot = screen.getByTestId('desktop-agent-slot')
    expect(slot.querySelector('svg')).toHaveClass('lucide-triangle-alert')
    expect(slot.querySelector('svg.lucide-x')).toBeNull()
    expect(slot).toHaveAttribute('aria-hidden', 'true')
    expect(screen.getByTestId('desktop-agent-chip-word')).toHaveTextContent('Not done')
  })

  it('hovering it sees it and holds its time; leaving lets it go; a press or a focus sees it too', () => {
    render(<MarkAt caption="It is 4." ending="done" slot="done" />)
    const face = screen.getByTestId('desktop-agent-mark-face')
    fireEvent.pointerEnter(face)
    expect(see).toHaveBeenCalledTimes(1)
    expect(hold).toHaveBeenLastCalledWith(true)
    fireEvent.pointerLeave(face)
    expect(hold).toHaveBeenLastCalledWith(false)
    pressDown(face)
    expect(see).toHaveBeenCalledTimes(2)
    fireEvent.focus(screen.getByTestId('desktop-agent-mark'))
    expect(see).toHaveBeenCalledTimes(3)
  })

  it('a focus inside it holds its time too, through a move within the face, and lets it go once it leaves', () => {
    render(<MarkAt caption="It is 4." ending="done" slot="done" />)
    const face = screen.getByTestId('desktop-agent-mark-face')
    const orb = screen.getByTestId('desktop-agent-mark')
    fireEvent.focus(orb)
    expect(see).toHaveBeenCalledTimes(1)
    expect(hold).toHaveBeenLastCalledWith(true)
    // The focus moves to another element of the face: still held.
    hold.mockClear()
    fireEvent.blur(orb, { relatedTarget: screen.getByTestId('desktop-agent-chip') })
    expect(hold).not.toHaveBeenCalled()
    // The pointer comes and goes while the focus is inside: still held.
    fireEvent.pointerEnter(face)
    fireEvent.pointerLeave(face)
    expect(hold).toHaveBeenLastCalledWith(true)
    // The focus leaves the face: let go.
    fireEvent.blur(orb, { relatedTarget: null })
    expect(hold).toHaveBeenLastCalledWith(false)
    // And the pointer over it holds it again on its own.
    fireEvent.pointerEnter(face)
    expect(hold).toHaveBeenLastCalledWith(true)
    fireEvent.pointerLeave(face)
    expect(hold).toHaveBeenLastCalledWith(false)
  })

  it('a focus the panel carries to its orb neither sees nor holds it; the person\'s own focus there does', () => {
    render(<MarkAt caption="It is 4." ending="done" slot="done" />)
    const orb = screen.getByTestId('desktop-agent-mark')
    act(() => { carryFocus(orb) })
    expect(document.activeElement).toBe(orb)
    expect(see).not.toHaveBeenCalled()
    expect(hold).not.toHaveBeenCalled()
    act(() => { orb.blur() })
    act(() => { orb.focus() })
    expect(see).toHaveBeenCalledTimes(1)
    expect(hold).toHaveBeenLastCalledWith(true)
  })

  const ends = <MarkAt caption="It is 4." ending="done" slot="done" />
  const face = () => screen.getByTestId('desktop-agent-mark-face')
  /** The window's place on the screen, and back after the case. */
  const moveWindow = (x: number, y: number, zoom = 1) => {
    for (const [name, value] of [['screenX', x], ['screenY', y], ['outerWidth', window.innerWidth * zoom]] as const) {
      const own = Object.getOwnPropertyDescriptor(window, name)
      Object.defineProperty(window, name, { configurable: true, value })
      onTestFinished(() => { if (own) Object.defineProperty(window, name, own); else Reflect.deleteProperty(window, name) })
    }
  }
  /** A pointer event with its place on the screen, which jsdom leaves out. */
  const pointerAt = (type: 'pointerover' | 'pointermove', x: number, y: number) => {
    const zoom = window.outerWidth / window.innerWidth || 1
    const e = new MouseEvent(type, { bubbles: true, screenX: x, screenY: y, clientX: (x - window.screenX) / zoom, clientY: (y - window.screenY) / zoom })
    act(() => { face().dispatchEvent(e) })
  }

  it('a live face neither sees nor holds anything', () => {
    render(<MarkAt caption="Click in Notes" />)
    fireEvent.pointerEnter(face())
    expect(see).not.toHaveBeenCalled()
    expect(hold).not.toHaveBeenCalled()
  })

  /** The face lays out *width* pt wide. */
  const faceIs = (width: number) => vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, width, 36))

  it('an ending whose face is smaller than the one before, with a still pointer beside it, is neither seen nor held; the pointer back on it is', () => {
    const box = faceIs(300)
    onTestFinished(() => box.mockRestore())
    const view = render(<MarkAt caption="Click in Notes" />)
    pointerAt('pointerover', 280, 18)
    box.mockReturnValue(new DOMRect(0, 0, 130, 36))
    view.rerender(ends)
    expect(see).not.toHaveBeenCalled()
    expect(hold).not.toHaveBeenCalled()
    pointerAt('pointermove', 100, 18)
    expect(see).toHaveBeenCalledTimes(1)
    expect(hold).toHaveBeenLastCalledWith(true)
  })

  it('an ending that comes under a pointer already on the face is seen and held, until the pointer leaves', () => {
    const box = faceIs(130)
    onTestFinished(() => box.mockRestore())
    const view = render(<MarkAt caption="Click in Notes" />)
    fireEvent.pointerEnter(face())
    view.rerender(ends)
    expect(see).toHaveBeenCalledTimes(1)
    expect(hold).toHaveBeenCalledExactlyOnceWith(true)
    fireEvent.pointerLeave(face())
    expect(hold).toHaveBeenLastCalledWith(false)
  })

  it('a pointer that left while the run went holds no ending', () => {
    const view = render(<MarkAt caption="Click in Notes" />)
    fireEvent.pointerEnter(face())
    fireEvent.pointerLeave(face())
    view.rerender(ends)
    expect(see).not.toHaveBeenCalled()
    expect(hold).not.toHaveBeenCalled()
  })

  it.each([
    ['away from', 400, false, 1],
    ['a little, still over', 104, true, 1],
    ['at 150% zoom, still over', 10, true, 1.5],
    ['at 80% zoom, away from', 40, false, 0.8],
  ])('a window that moved %s a still pointer: only a pointer that is over the face holds the ending', (_case, left, holds, zoom) => {
    const box = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({ left: 0, top: 0, right: 130, bottom: 36, width: 130, height: 36, x: 0, y: 0, toJSON: () => ({}) } as DOMRect)
    onTestFinished(() => box.mockRestore())
    moveWindow(100, 50, zoom)
    const view = render(<MarkAt caption="Click in Notes" />)
    pointerAt('pointerover', 160, 60)
    moveWindow(left, 50, zoom)
    view.rerender(ends)
    expect(see).toHaveBeenCalledTimes(holds ? 1 : 0)
    expect(hold).toHaveBeenCalledTimes(holds ? 1 : 0)
  })

  it('an ending that comes while the person\'s focus is on the orb is seen and held; one on a control that leaves with the run is not', () => {
    const view = render(<MarkAt caption="Click in Notes" />)
    act(() => { screen.getByTestId('desktop-agent-mark').focus() })
    view.rerender(ends)
    expect(see).toHaveBeenCalledTimes(1)
    expect(hold).toHaveBeenLastCalledWith(true)
    view.unmount()
    see.mockClear()
    hold.mockClear()
    const next = render(<MarkAt caption="Click in Notes" />)
    act(() => { screen.getByTestId('desktop-agent-stop').focus() })
    next.rerender(ends)
    expect(see).not.toHaveBeenCalled()
    expect(hold).not.toHaveBeenCalled()
  })
})

describe('Mark: a press on the face', () => {
  it('opens the island on the release, on the word, on the caption or on the room between them, with no click', () => {
    const view = render(<MarkAt caption="" />)
    for (const caption of ['', 'Look at Calculator']) {
      view.rerender(<MarkAt caption={caption} />)
      for (const id of [caption ? 'desktop-agent-caption' : 'desktop-agent-chip-word', 'desktop-agent-mark-face', 'desktop-agent-chip']) {
        const el = screen.getByTestId(id)
        pressDown(el)
        expect(expand).not.toHaveBeenCalled()
        release(el)
        expect(expand).toHaveBeenCalledTimes(1)
        expand.mockClear()
      }
    }
  })

  it('the caption and the word change between the press and the release, and the island still opens', () => {
    const view = render(<MarkAt caption="Look at Calculator" />)
    pressDown(screen.getByTestId('desktop-agent-caption'))
    view.rerender(<MarkAt caption="" run="paused" />)
    release(screen.getByTestId('desktop-agent-chip-word'))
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
    await act(async () => { await Promise.resolve() })
    expect(screen.queryByTestId('desktop-agent-caption')).toBeNull()
    // The face loses its caption line: the release lands on what was under it.
    release(screen.getByTestId('around'))
    expect(expand).toHaveBeenCalledTimes(1)
    // One release, one open: the press is over.
    release(screen.getByTestId('around'))
    expect(expand).toHaveBeenCalledTimes(1)
  })

  it('Stop and Resume take their own presses and never open it', () => {
    render(<MarkAt caption="" run="paused" />)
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

  it('a release with no press on the face, another button, another pointer or a cancelled press opens nothing', () => {
    render(<MarkAt caption="" />)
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
    pressDown(word)
    release(word)
    expect(expand).toHaveBeenCalledTimes(1)
  })
})

describe('Mark: Send with the kept words while a hands-free utterance waits for a press', () => {
  it('shows under the run\'s row, named by Send and the words it sends; its press takes them and opens nothing', () => {
    const takeHeard = vi.fn(() => true)
    render(<MarkAt caption="Look at Calculator" handsFree={{ holding: true, heard: 'did you see the game', takeHeard, open: true }} />)
    expect(screen.getByTestId('desktop-agent-caption')).toBeInTheDocument()
    const take = screen.getByTestId('desktop-agent-take-heard')
    expect(take).toHaveAccessibleName('Send “did you see the game”')
    expect(take).toHaveTextContent('Send “did you see the game”')
    // Stop stays first.
    expect(tabStops()).toEqual(['desktop-agent-stop', 'desktop-agent-stop-listening', 'desktop-agent-take-heard'])
    pressDown(take)
    release(take)
    fireEvent.click(take)
    expect(takeHeard).toHaveBeenCalledTimes(1)
    expect(expand).not.toHaveBeenCalled()
  })
})

describe('Mark: with the ghost and the face the surface left over it', () => {
  const box = { width: 160, height: 80 }
  const fitFor = (held: boolean): IslandFit => ({ box, held, clamp: null, contentRef: () => {}, settled: () => {}, check: () => ({ held, clamp: null, box }) })
  /** The capsule and the surface share one press, as on the panel's page. */
  function OnSurface({ face, held = false }: { face: IslandView; held?: boolean }) {
    const press = useCapsulePress(expand)
    return (
      <DesktopAgentSurface face={face} fit={fitFor(held)} still={false} ghost={<SurfaceGhost mood="working" still={false} bob />} coverPress={{ mark: expand }}>
        {face === 'mark' ? <MarkAt caption="Look at Calculator" press={press} /> : (
          <div className="pointer-events-auto" data-testid="island-face"><button type="button">Allow</button></div>
        )}
      </DesktopAgentSurface>
    )
  }

  beforeEach(() => {
    // Faces fill the window; a control stands clear of the press.
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      return this instanceof HTMLButtonElement ? new DOMRect(300, 0, 20, 20) : new DOMRect(0, 0, 480, 200)
    })
  })

  it('neither takes a press, and a press on the capsule opens the island', () => {
    const view = render(<OnSurface face="island" />)
    view.rerender(<OnSurface face="mark" />)
    const copy = screen.getByTestId('desktop-agent-leaving').firstElementChild as HTMLElement
    expect(copy).not.toBeNull()
    expect(copy).toHaveAttribute('inert')
    for (const node of [copy, ...copy.querySelectorAll<HTMLElement>('*')]) expect(node.style.pointerEvents).toBe('none')
    // The ghost's art sits over the face's own orb button, and lets every press through to it.
    expect(screen.getByTestId('desktop-agent-ghost-spot')).toHaveClass('pointer-events-none')
    const caption = screen.getByTestId('desktop-agent-caption')
    pressDown(caption)
    release(caption)
    expect(expand).toHaveBeenCalledTimes(1)
    // The orb is a button of its own: its click opens the island.
    fireEvent.click(screen.getByTestId('desktop-agent-mark'))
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
    pressDown(screen.getByTestId('desktop-agent-caption'))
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

describe('the slot: Stop is a button, never a glyph', () => {
  // A tinted circle with a small square reads as a state light. Stop has an
  // edge no glyph has, and its word.
  it('no slot glyph has the Stop button\'s class list, nor its edge', () => {
    const glyphs = Object.keys(SLOT_GLYPHS) as OrbSlot[]
    expect(glyphs.length).toBeGreaterThan(0)
    const view = render(<StopButton panel={panelFor()} busy={false} />)
    const button = screen.getByTestId('desktop-agent-stop')
    const stopClasses = [...button.classList].sort().join(' ')
    expect(button).toHaveClass('border', 'h-6')
    expect(button).toHaveAccessibleName('Stop')
    expect(button).toHaveTextContent('Stop')
    view.unmount()
    for (const slot of glyphs) {
      const shown = render(<SlotGlyph slot={slot} />)
      const glyph = screen.getByTestId('desktop-agent-slot')
      expect([...glyph.classList].sort().join(' ')).not.toBe(stopClasses)
      expect(glyph).not.toHaveClass('border')
      shown.unmount()
    }
  })
})
