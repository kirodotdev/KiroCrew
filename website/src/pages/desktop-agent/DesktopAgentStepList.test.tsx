/**
 * The opened run's step feed and reply keep their newest line in view, and
 * with their scrollbars hidden at rest each fades the edge that hides more of
 * it: at the newest line the top, since the start is out of view. A reply
 * that was finished when the island opened shows from its top.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { installInitialResizeObserver } from '../../test/initialResizeObserver'
import { edgeMask } from '../../components/chat-input/CuedScrollBox'
import { i18nT } from '../../i18n/t'
import { Reply, StepList } from './DesktopAgentStepList'
import type { DesktopAgentFeed, DesktopAgentStep } from './desktopAgentSteps'

const ABOVE = edgeMask({ top: true, bottom: false })
const BELOW = edgeMask({ top: false, bottom: true })
const VIEW_PX = 96

/** Gives the box with test id *id* a 96 px view of *content.px* px, which a
 *  test may change between renders, and a scroll offset held to that range
 *  as a browser holds it; jsdom lays nothing out. */
function clip(id: string, content: { px: number }) {
  const sh = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollHeight')
  const ch = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight')
  const own = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollTop')
  const st = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollTop')
  const mine = (el: HTMLElement) => el.dataset?.testid === id
  let offset = 0
  Object.defineProperty(HTMLElement.prototype, 'scrollHeight', { configurable: true, get() { return mine(this) ? content.px : 0 } })
  Object.defineProperty(HTMLElement.prototype, 'clientHeight', { configurable: true, get() { return mine(this) ? VIEW_PX : 0 } })
  Object.defineProperty(HTMLElement.prototype, 'scrollTop', {
    configurable: true,
    get() { return mine(this) ? offset : st?.get?.call(this) ?? 0 },
    set(v: number) {
      if (mine(this)) offset = Math.max(0, Math.min(v, content.px - VIEW_PX))
      else st?.set?.call(this, v)
    },
  })
  // The edge hook takes its first measurement from the observer's first
  // delivery, as a browser makes it.
  installInitialResizeObserver()
  onTestFinished(() => {
    vi.unstubAllGlobals()
    if (sh) Object.defineProperty(HTMLElement.prototype, 'scrollHeight', sh)
    else delete (HTMLElement.prototype as { scrollHeight?: number }).scrollHeight
    if (ch) Object.defineProperty(HTMLElement.prototype, 'clientHeight', ch)
    else delete (HTMLElement.prototype as { clientHeight?: number }).clientHeight
    if (own) Object.defineProperty(HTMLElement.prototype, 'scrollTop', own)
    else delete (HTMLElement.prototype as { scrollTop?: number }).scrollTop
  })
}

function steps(n: number): DesktopAgentStep[] {
  return Array.from({ length: n }, (_, i) => ({ id: `call-${i}`, tool: 'computer_click', app: `App ${i}`, key: '', done: true, failed: false }))
}

function feedOf(over: Partial<DesktopAgentFeed> = {}): DesktopAgentFeed {
  return { steps: [], reply: '', replyLast: false, streaming: false, ...over }
}

const feedList = (n: number) => <StepList feed={feedOf({ steps: steps(n) })} live run="running" still />
const replyOf = (text: string) => <Reply feed={feedOf({ reply: text, streaming: true })} slot="slot-1" />

/** *box* shows its newest line with its start hidden: it says more lies above
 *  and fades its top; scrolled back to its start it fades its foot instead. */
function cuesFromNewest(box: HTMLElement) {
  expect(box).toHaveAttribute('data-more-above')
  expect(box).not.toHaveAttribute('data-more-below')
  expect(box.className).toContain(ABOVE)
  act(() => { box.scrollTop = 0; fireEvent.scroll(box) })
  expect(box).toHaveAttribute('data-more-below')
  expect(box).not.toHaveAttribute('data-more-above')
  expect(box.className).toContain(BELOW)
  expect(box.className).not.toContain(ABOVE)
}

/** *box* shows all of itself: no cue, no fade. */
function noCue(box: HTMLElement) {
  expect(box).not.toHaveAttribute('data-more-above')
  expect(box).not.toHaveAttribute('data-more-below')
  expect(box.className).not.toContain(ABOVE)
  expect(box.className).not.toContain(BELOW)
}

describe('desktop agent step feed: edge cues', () => {
  it('at its newest step fades its top, where earlier steps are hidden', () => {
    clip('desktop-agent-feed', { px: 496 })
    renderWithProviders(feedList(19))
    cuesFromNewest(screen.getByTestId('desktop-agent-feed'))
  })

  it('a step that makes it scroll gives it the top fade as it follows', () => {
    const content = { px: 80 }
    clip('desktop-agent-feed', content)
    const view = renderWithProviders(feedList(3))
    noCue(screen.getByTestId('desktop-agent-feed'))
    content.px = 496
    view.rerender(feedList(19))
    cuesFromNewest(screen.getByTestId('desktop-agent-feed'))
  })
})

describe('desktop agent reply: edge cues', () => {
  it('a reply longer than its three lines fades its top, where its start is hidden', () => {
    clip('desktop-agent-reply', { px: 496 })
    renderWithProviders(replyOf('A long reply. '.repeat(40)))
    cuesFromNewest(screen.getByTestId('desktop-agent-reply'))
  })

  it('a reply that fits has no fade, and gains the top fade as it streams past its lines', () => {
    const content = { px: 60 }
    clip('desktop-agent-reply', content)
    const view = renderWithProviders(replyOf('Done.'))
    noCue(screen.getByTestId('desktop-agent-reply'))
    content.px = 496
    view.rerender(replyOf(`Done. ${'More words came. '.repeat(40)}`))
    cuesFromNewest(screen.getByTestId('desktop-agent-reply'))
  })
})

describe('desktop agent reply: where it starts', () => {
  const replied = (reply: string, streaming: boolean) => feedOf({ reply, streaming })
  const reply = () => screen.getByTestId('desktop-agent-reply')

  /** jsdom lays nothing out: every element is 500 px tall. */
  beforeEach(() => { vi.spyOn(Element.prototype, 'scrollHeight', 'get').mockReturnValue(500) })
  afterEach(() => { vi.restoreAllMocks() })

  it('opens at its top when it is finished, and stays there', () => {
    const view = renderWithProviders(<Reply feed={replied('9 sessions. Waiting for you: "A".', false)} slot="s" />)
    expect(reply().scrollTop).toBe(0)
    view.rerender(<Reply feed={replied('9 sessions. Waiting for you: "A". More.', false)} slot="s" />)
    expect(reply().scrollTop).toBe(0)
  })

  it('follows its newest line while it streams, also once it is done', () => {
    const view = renderWithProviders(<Reply feed={replied('9 sess', true)} slot="s" />)
    expect(reply().scrollTop).toBe(500)
    reply().scrollTop = 440
    view.rerender(<Reply feed={replied('9 sessions.', true)} slot="s" />)
    expect(reply().scrollTop).toBe(500)
    reply().scrollTop = 440
    view.rerender(<Reply feed={replied('9 sessions. Done.', false)} slot="s" />)
    expect(reply().scrollTop).toBe(500)
  })

  it('stays where the person scrolled while it streams', () => {
    const view = renderWithProviders(<Reply feed={replied('9 sess', true)} slot="s" />)
    reply().scrollTop = 100
    fireEvent.scroll(reply())
    view.rerender(<Reply feed={replied('9 sessions.', true)} slot="s" />)
    expect(reply().scrollTop).toBe(100)
  })

  it('follows a new reply that starts to stream in the open box', () => {
    const view = renderWithProviders(<Reply feed={replied('Looking.', false)} slot="s" />)
    expect(reply().scrollTop).toBe(0)
    view.rerender(<Reply feed={replied('9 sess', true)} slot="s" />)
    expect(reply().scrollTop).toBe(500)
    // From then on it is a box like any other: scrolled up, it stays.
    reply().scrollTop = 100
    fireEvent.scroll(reply())
    view.rerender(<Reply feed={replied('9 sessions.', true)} slot="s" />)
    expect(reply().scrollTop).toBe(100)
  })
})

describe('the mark of a call that returned', () => {
  it('is a cross where its backend says that it failed, and a check where it did its work', () => {
    const [read, used] = steps(2)
    renderWithProviders(<StepList feed={feedOf({ steps: [{ ...read, tool: 'read_file', app: '', error: true }, { ...used, tool: 'connector', app: 'Jira' }] })} live run="running" still />)
    const said = screen.getAllByTestId('desktop-agent-step').map(row => row.textContent)
    expect(said[0]).toContain(i18nT('desktopAgent.panel.step_not_done'))
    expect(said[1]).toContain(i18nT('desktopAgent.panel.status_done'))
  })
})
