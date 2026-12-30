/**
 * What the pill says of a run (`DesktopAgentRun.tsx`): the one line beside the icon,
 * whose press opens the run, and the head row of the run's card. That row holds Stop
 * and its Pause or Resume while the run is live and names no step; after it, the whole
 * reply in a box that scrolls and fades the edge that hides more of it, or how the run
 * ended beside its glyph. The button that hides the panel is there during a run only
 * while a way back works. The faces inside the whole panel are
 * `DesktopAgentPage.test.tsx`'s.
 */
import { describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { installInitialResizeObserver } from '../../test/initialResizeObserver'
import { edgeMask } from '../../components/chat-input/CuedScrollBox'
import { i18nT } from '../../i18n/t'
import { HideTipContext } from './DesktopAgentHide'
import { RunHead, RunLabel, type RunHeadProps } from './DesktopAgentRun'
import { SLOT_GLYPHS, SlotGlyph, StopButton } from './DesktopAgentSlot'
import type { OrbSlot } from './orbRuling'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'

const VIEW_PX = 180
const STEP = { id: 'c1', tool: 'computer_click', app: 'Notes', key: '', done: true, failed: false }

/** Gives the reply's box a view of 180 px of *content.px* px, and a scroll offset held to that
 *  range as a browser holds it; jsdom lays nothing out. */
function clip(content: { px: number }) {
  const sizes = ['scrollHeight', 'clientHeight', 'scrollTop'] as const
  const kept = sizes.map(name => Object.getOwnPropertyDescriptor(HTMLElement.prototype, name))
  const mine = (el: HTMLElement) => el.dataset?.testid === 'desktop-agent-reply'
  let offset = 0
  const give = (name: string, get: (el: HTMLElement) => number, set?: (v: number) => void) =>
    Object.defineProperty(HTMLElement.prototype, name, { configurable: true, get() { return mine(this) ? get(this) : 0 }, set(v: number) { if (mine(this)) set?.(v) } })
  give('scrollHeight', () => content.px)
  give('clientHeight', () => VIEW_PX)
  give('scrollTop', () => offset, v => { offset = Math.max(0, Math.min(v, content.px - VIEW_PX)) })
  // The edge hook takes its first measurement from the observer's first delivery.
  installInitialResizeObserver()
  onTestFinished(() => {
    vi.unstubAllGlobals()
    sizes.forEach((name, i) => {
      const own = kept[i]
      if (own) Object.defineProperty(HTMLElement.prototype, name, own)
      else delete (HTMLElement.prototype as unknown as Record<string, unknown>)[name]
    })
  })
}

const panelOf = (over: Record<string, unknown> = {}) => ({
  live: true, stoppable: true, run: 'running', stopping: false, listening: false, speaking: false, slot: 'desktop-1', handsFree: { talk: null },
  stop: vi.fn(), pause: vi.fn(), resume: vi.fn(), closePanel: vi.fn(), feed: { steps: [STEP], reply: '', replyLast: false, streaming: false }, ...over,
}) as unknown as DesktopAgentPanel
const ended = (reply = '') => panelOf({ live: false, stoppable: false, run: 'idle', feed: { steps: [STEP], reply, replyLast: true, streaming: false } })

function head(panel: DesktopAgentPanel, over: Partial<RunHeadProps> = {}, ways = { shortcut: '', menuBar: true, works: true }) {
  return (
    <HideTipContext.Provider value={{ shown: false, top: null, ...ways }}>
      <RunHead panel={panel} answer={false} glyph="none" words="Working in Notes" said stopping={false} {...over} />
    </HideTipContext.Provider>
  )
}
const buttons = () => screen.getAllByRole('button').map(b => b.dataset.testid)

describe('the one line beside the icon', () => {
  it('says its words and opens the run on a press of the first button alone', () => {
    const open = vi.fn()
    renderWithProviders(<RunLabel words="Working in Notes" onOpen={open} />)
    const label = screen.getByTestId('desktop-agent-run-label')
    expect(label).toHaveTextContent('Working in Notes')
    // The icon is the button; the line is for the eye.
    expect(label).toHaveAttribute('aria-hidden', 'true')
    expect(screen.queryByRole('button')).toBeNull()
    fireEvent.pointerUp(label, { button: 2 })
    expect(open).not.toHaveBeenCalled()
    fireEvent.pointerUp(label, { button: 0 })
    expect(open).toHaveBeenCalledTimes(1)
  })
})

it('a long status goes on in a second line, and an app name is not cut', () => {
  const words = 'Wartet, solange du Google Chrome nutzt'
  renderWithProviders(<><RunLabel words={words} onOpen={() => {}} />{head(panelOf(), { words })}</>)
  for (const shown of screen.getAllByText(words)) {
    expect(shown).toHaveClass('line-clamp-2', 'break-words')
    expect(shown).not.toHaveClass('truncate')
  }
  expect(screen.getAllByText(words)).toHaveLength(2)
})

describe('the head row of a live run', () => {
  it('holds Stop first, then the words, Pause and the button that hides, and no step', () => {
    renderWithProviders(head(panelOf()))
    expect(buttons()).toEqual(['desktop-agent-stop', 'desktop-agent-pause', 'desktop-agent-hide'])
    expect(screen.getByTestId('desktop-agent-now')).toHaveTextContent('Working in Notes')
    expect(screen.getByTestId('desktop-agent-run-row')).not.toHaveTextContent('Click')
    // Beside Stop and Pause a cross would read as a way to end the run: it is the word.
    expect(screen.getByTestId('desktop-agent-hide')).toHaveTextContent('Hide')
    expect(screen.getByTestId('desktop-agent-hide').querySelector('svg')).toBeNull()
    expect(screen.getByTestId('desktop-agent-hide')).toHaveAccessibleName('Hide Ask Kiro Crew')
  })

  it('paused, it holds Resume in the place of Pause', () => {
    renderWithProviders(head(panelOf({ run: 'paused' }), { words: 'Paused' }))
    expect(buttons()).toEqual(['desktop-agent-stop', 'desktop-agent-resume', 'desktop-agent-hide'])
  })

  it('with a Stop on its way, Stop is busy and there is nothing to pause', () => {
    renderWithProviders(head(panelOf({ stopping: true }), { words: 'Stopping', stopping: true }))
    expect(screen.getByTestId('desktop-agent-stop')).toHaveAttribute('data-stop-busy', 'true')
    expect(buttons()).toEqual(['desktop-agent-stop', 'desktop-agent-hide'])
  })

  it.each([
    ['the shortcut', { shortcut: '⌥Space', menuBar: false, works: true }, true, 'Hide. The run goes on. Stop the run with ⌥Space.'],
    ['the menu bar icon', { shortcut: '⌥Space', menuBar: true, works: true }, true, 'Hide. The run goes on. Open it again from the menu bar.'],
    ['one of them, asked of the app again', { shortcut: '', menuBar: false, works: true }, true, 'Hide. The run goes on.'],
    ['neither', { shortcut: '', menuBar: false, works: false }, false, ''],
  ])('with %s to bring it back or stop the run, the panel can be hidden or not, and the line says which', (_way, ways, can, line) => {
    const panel = panelOf()
    renderWithProviders(head(panel, {}, ways))
    const hide = screen.queryByTestId('desktop-agent-hide')
    expect(hide !== null).toBe(can)
    if (!hide) return
    expect(hide).toHaveAccessibleDescription(line)
    fireEvent.click(hide)
    expect(panel.closePanel).toHaveBeenCalledWith(true)
    expect(panel.stop).not.toHaveBeenCalled()
  })

  it('while only sub-agents work the shortcut opens the panel, so the line says that', () => {
    renderWithProviders(head(panelOf({ helpersOnly: true }), {}, { shortcut: '⌥Space', menuBar: false, works: true }))
    expect(screen.getByTestId('desktop-agent-hide')).toHaveAccessibleDescription('Hide. The run goes on. Open it again with ⌥Space.')
  })
})

describe('the head row of a run that is over', () => {
  it('shows the whole reply beside the glyph, with no Stop', () => {
    const reply = 'It is **4**. '.repeat(60).trim()
    renderWithProviders(head(ended(reply), { answer: true, glyph: 'done', words: 'Done', said: false }))
    expect(screen.getByTestId('desktop-agent-slot')).toHaveAttribute('data-desktop-agent-slot', 'done')
    expect(screen.getByTestId('desktop-agent-reply').textContent?.match(/It is 4\./g)).toHaveLength(60)
    expect(screen.queryByTestId('desktop-agent-now')).toBeNull()
    expect(buttons()).toEqual(['desktop-agent-hide'])
    expect(screen.getByTestId('desktop-agent-hide').querySelector('svg')).not.toBeNull()
    expect(screen.getByTestId('desktop-agent-hide')).toHaveTextContent('')
  })

  it('with no reply it says how it ended', () => {
    renderWithProviders(head(ended(), { glyph: 'notdone', words: 'Not done · Click in Notes', said: false }))
    expect(screen.getByTestId('desktop-agent-now')).toHaveTextContent('Not done · Click in Notes')
    expect(screen.getByTestId('desktop-agent-now')).not.toHaveAttribute('aria-hidden')
  })

  it('a reply past its room starts at its first line and fades the edge that hides more', () => {
    clip({ px: 496 })
    renderWithProviders(head(ended('A long reply. '.repeat(40)), { answer: true, glyph: 'done' }))
    const box = screen.getByTestId('desktop-agent-reply')
    expect(box.scrollTop).toBe(0)
    expect(box).toHaveAttribute('data-more-below')
    expect(box.className).toContain(edgeMask({ top: false, bottom: true }))
    act(() => { box.scrollTop = 496; fireEvent.scroll(box) })
    expect(box).toHaveAttribute('data-more-above')
    expect(box).not.toHaveAttribute('data-more-below')
  })

  it('a reply that fits has no fade', () => {
    clip({ px: 60 })
    renderWithProviders(head(ended('Done.'), { answer: true, glyph: 'done' }))
    expect(screen.getByTestId('desktop-agent-reply')).not.toHaveAttribute('data-more-below')
  })
})

describe('a double click on Stop', () => {
  const click = (detail: number) => fireEvent.click(screen.getByTestId('desktop-agent-stop'), { detail })

  it('that began before the button was there is no press of it; the next click is', () => {
    const panel = panelOf()
    renderWithProviders(head(panel))
    click(2)
    expect(panel.stop).not.toHaveBeenCalled()
    click(1)
    expect(panel.stop).toHaveBeenCalledTimes(1)
  })

  it('that began on it is two', () => {
    const panel = panelOf()
    renderWithProviders(head(panel))
    click(1)
    click(2)
    expect(panel.stop).toHaveBeenCalledTimes(2)
  })
})

describe('Stop is a button, never a glyph', () => {
  // A tinted circle with a small square reads as a state light. Stop has an
  // edge no glyph has, and its word.
  it('no glyph has the Stop button\'s class list, nor its edge', () => {
    const glyphs = Object.keys(SLOT_GLYPHS) as OrbSlot[]
    expect(glyphs.length).toBeGreaterThan(0)
    const view = renderWithProviders(<StopButton panel={panelOf()} busy={false} />)
    const button = screen.getByTestId('desktop-agent-stop')
    const stopClasses = [...button.classList].sort().join(' ')
    expect(button).toHaveClass('border', 'h-7')
    expect(button).toHaveAccessibleName(i18nT('desktopAgent.panel.stop'))
    expect(button).toHaveTextContent('Stop')
    view.unmount()
    for (const slot of glyphs) {
      const shown = renderWithProviders(<SlotGlyph slot={slot} />)
      const glyph = screen.getByTestId('desktop-agent-slot')
      expect([...glyph.classList].sort().join(' ')).not.toBe(stopClasses)
      expect(glyph).not.toHaveClass('border')
      shown.unmount()
    }
  })
})
