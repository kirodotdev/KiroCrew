import { readdirSync, readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { useRef } from 'react'
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, render, within } from '@testing-library/react'
import ChatMessageList from '../app-sdk/ChatMessageList'
import AssistantMessage from '../pages/chat/AssistantMessage'
import MarkdownRenderer from '../components/MarkdownRenderer'
import TranscriptScrollShell, { PANE_WIDTH_PROPERTY, PANE_WIDTH_REST_MS } from '../pages/chat/TranscriptScrollShell'
import { beginPanelSlide } from '../utils/panelSlide'
import { readIndexCss } from './indexCssSource'

const TABLE = '| Signal | Value |\n| --- | --- |\n| `sample.daily.messages` | 42 |'
// The CSS matches the renderer's stable root wrapper, not all descendant
// tables: nested list/quote tables and formatted code cards must stay local.
const TABLE_SELECTOR = '[data-role="assistant"] > .message-bubble:not([data-bordered]) > [data-image-scope] > div > .markdown-table'
const here = dirname(fileURLToPath(import.meta.url))
const css = readIndexCss()

// ChatPage composes owners under pages/chat/page/ (and its useChatPage* siblings),
// so the pins read the page and those owners.
function chatPageSource(): string {
  const pages = resolve(here, '../pages')
  const owners = resolve(pages, 'chat', 'page')
  return [
    readFileSync(resolve(pages, 'ChatPage.tsx'), 'utf8'),
    ...readdirSync(owners).filter(f => /\.tsx?$/.test(f) && !/\.test\./.test(f)).sort()
      .map(f => readFileSync(resolve(owners, f), 'utf8')),
    ...readdirSync(pages).filter(f => /^useChatPage.*\.ts$/.test(f) && !/\.test\./.test(f)).sort()
      .map(f => readFileSync(resolve(pages, f), 'utf8')),
  ].join('\n')
}

describe('transcript table breakout contract', () => {
  it('matches top-level tables through the actual shared message renderer', () => {
    const { container } = render(<ChatMessageList messages={[{ role: 'assistant', content: `Before.\n\n${TABLE}\n\nAfter.` }]} running={false} />)
    const table = container.querySelector(TABLE_SELECTOR)
    expect(table).not.toBeNull()
    expect(table?.closest('.chat-message-body')).not.toBeNull()
    expect(css).toContain(`${TABLE_SELECTOR}[data-expanded] {`)
    expect(css).toContain(`.chat-message-body:has(${TABLE_SELECTOR}),`)
  })

  it('contains offscreen copy announcements in the table scroll wrapper', () => {
    const { container } = render(<ChatMessageList messages={[{ role: 'assistant', content: TABLE }]} running={false} />)
    // The scroller is the table root's direct child and owns `overflow-x-auto`;
    // the overflow fade is a `mask-image` on the scroller itself, so no wrapper
    // node sits between the root and the scroller.
    const scroll = container.querySelector(`${TABLE_SELECTOR} > .overflow-x-auto`)
    // An absolute sr-only status span inside the bubble could widen the
    // transcript once the bubble is unclipped. The cell chip's live region is
    // portaled to <body>, so none sits in the table, and the scroller still
    // gives any absolute descendant a local containing block.
    expect(scroll).toHaveClass('relative')
    expect(container.querySelector('[role="status"][aria-live="polite"]')).toBeNull()
    expect(document.querySelector('[role="status"][aria-live="polite"]')).toHaveClass('sr-only')
  })

  it('keeps every breakout table out of the turn rail\'s band instead of hiding the rail', () => {
    // The rail is static: index.css clears the 40px band the minimap needs
    // (MIN_GUTTER_PX — its 28px button sits 8px in from the edge) on BOTH
    // sides, so the minimap never has to know tables exist. No table probe,
    // drag hold, focus hand-off or table mutation watch in the component.
    const minimap = readFileSync(resolve(here, '../pages/chat/TurnNavigationMinimap.tsx'), 'utf8')
    expect(minimap).toContain('const MIN_GUTTER_PX = 40')
    expect(minimap).not.toContain('.markdown-table')
    expect(minimap).not.toContain('holdOverTables')
    expect(minimap).not.toContain('measureRef')
    // 80px = 2 × MIN_GUTTER_PX: the smallest clearance that keeps a table out
    // of the 8..36px band the button paints into while matching the
    // free-gutter floor the rail itself applies (no wider, so tables keep
    // every pixel the rail does not need). In px, like the constant: a rem
    // clearance shrinks under a browser's smaller root font while the rail's
    // band does not.
    const clearance = css.match(/\.markdown-table\[data-expanded\] \{[^}]*width: max\(100%, calc\(var\(--chat-pane-width, 100%\) - (\d+)px\)\)/)
    expect(clearance).not.toBeNull()
    expect(Number(clearance![1]) / 2).toBe(40)
  })

  it('breakout leaves inline code on the message\'s ordinary wrap rules', () => {
    // A pane-wide `word-break: normal` on table code made an identifier pill
    // unbreakable, so on a phone the column ran past the pane edge and the
    // pill clipped with no scroll cue. Widening a table must not change how
    // its code wraps: no code rule under the breakout selector, and the
    // inherited message rule still governs.
    expect(css).not.toMatch(new RegExp(`${TABLE_SELECTOR.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}[^{]*\\bcode\\b[^{]*\\{`))
    expect(css).toMatch(/\.msg-content :not\(pre\)>code\{[^}]*word-break:break-all/)
  })

  it('matches the main-page assistant without depending on the SDK extra wrapper', () => {
    const { container } = render(<div className="chat-message-body"><AssistantMessage content={TABLE} isStreaming={false} /></div>)
    expect(container.querySelector(`.chat-message-body:has(${TABLE_SELECTOR})`)).not.toBeNull()
    const main = chatPageSource()
    expect(main).toContain('chat-message-body flex flex-col gap-0.5 min-w-0 overflow-clip max-w-full')
  })

  it('keeps a table at the reading column\'s width until its Expand toggle is pressed, and back', () => {
    // The breakout width rule is gated on `data-expanded`: no ungated rule
    // may widen a top-level table by default.
    expect(css).not.toContain(`${TABLE_SELECTOR} {`)
    const { container } = render(<ChatMessageList messages={[{ role: 'assistant', content: TABLE }]} running={false} />)
    const table = container.querySelector(TABLE_SELECTOR)!
    const toggle = table.querySelector<HTMLButtonElement>('[data-testid="table-expand"]')!
    expect(table).not.toHaveAttribute('data-expanded')
    expect(container.querySelector(`${TABLE_SELECTOR}[data-expanded]`)).toBeNull()
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(toggle).toHaveAccessibleName('Widen table')
    expect(toggle).toHaveAttribute('title', 'Widen table')
    expect(toggle).toHaveTextContent('Widen')

    act(() => toggle.click())
    expect(container.querySelector(`${TABLE_SELECTOR}[data-expanded]`)).toBe(table)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    // The accessible name and title flip with the visible word, so a
    // voice-control user can say what they see.
    expect(toggle).toHaveAccessibleName('Narrow table')
    expect(toggle).toHaveAttribute('title', 'Narrow table')
    expect(toggle).toHaveTextContent('Narrow')

    act(() => toggle.click())
    expect(table).not.toHaveAttribute('data-expanded')
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(toggle).toHaveAccessibleName('Widen table')
  })

  it('widens or narrows every table with one press, and a reload keeps the choice', () => {
    // One chat setting, not per-table state: a press on any table reaches the
    // others, and a remount (what a reload is) reads it back. A stored
    // non-boolean widens nothing.
    localStorage.setItem('mc-chat-config', JSON.stringify({ widenTables: 'yes' }))
    const reply = [{ role: 'assistant' as const, content: `${TABLE}\n\nBetween.\n\n${TABLE}` }]
    const widened = (c: HTMLElement) => c.querySelectorAll(`${TABLE_SELECTOR}[data-expanded]`).length
    const toggles = (c: HTMLElement) => c.querySelectorAll<HTMLButtonElement>(`${TABLE_SELECTOR} [data-testid="table-expand"]`)

    const first = render(<ChatMessageList messages={reply} running={false} />)
    expect(first.container.querySelectorAll(TABLE_SELECTOR)).toHaveLength(2)
    expect(widened(first.container)).toBe(0)
    act(() => toggles(first.container)[0].click())
    expect(widened(first.container)).toBe(2)
    for (const toggle of toggles(first.container)) expect(toggle).toHaveAttribute('aria-expanded', 'true')
    first.unmount()

    const reloaded = render(<ChatMessageList messages={reply} running={false} />)
    expect(widened(reloaded.container)).toBe(2)
    act(() => toggles(reloaded.container)[1].click())
    expect(widened(reloaded.container)).toBe(0)
    reloaded.unmount()

    const again = render(<ChatMessageList messages={reply} running={false} />)
    expect(again.container.querySelectorAll(TABLE_SELECTOR)).toHaveLength(2)
    expect(widened(again.container)).toBe(0)
  })

  it('says so, and changes no table, when the storage refuses to keep the choice', () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('storage disabled') })
    onTestFinished(() => setItem.mockRestore())
    const { container } = render(<ChatMessageList messages={[{ role: 'assistant', content: `${TABLE}\n\nBetween.\n\n${TABLE}` }]} running={false} />)
    const pressed = container.querySelector(TABLE_SELECTOR)!
    act(() => pressed.querySelector<HTMLButtonElement>('[data-testid="table-expand"]')!.click())
    // A width a reload would discard is not shown as if it were kept.
    expect(container.querySelector(`${TABLE_SELECTOR}[data-expanded]`)).toBeNull()
    const notice = within(pressed as HTMLElement).getByRole('alert')
    expect(notice).toHaveTextContent("Couldn't save the table width in this browser")
    act(() => within(notice).getByRole('button', { name: /dismiss/i }).click())
    expect(within(pressed as HTMLElement).queryByRole('alert')).toBeNull()
  })

  it('shows the Expand toggle only on a top-level table in an unbordered bubble', () => {
    // Hidden everywhere by default; revealed by the same top-level selector
    // the width rule uses, and only on a viewport where expanding can widen.
    expect(css).toMatch(/\.markdown-table-expand \{\s*display: none;\s*\}/)
    expect(css).toContain(`@media (min-width: 880px) {\n  .chat-container ${TABLE_SELECTOR} .markdown-table-expand {\n    display: flex;`)
  })

  it('does not widen nested quotation/list tables or user messages', () => {
    const quoted = TABLE.split('\n').map(line => `> ${line}`).join('\n')
    const listed = `- Nested table\n\n${TABLE.split('\n').map(line => `  ${line}`).join('\n')}`
    const { container } = render(<ChatMessageList messages={[
      { role: 'assistant', content: `${quoted}\n\n${listed}` },
      { role: 'user', content: TABLE },
    ]} running={false} />)
    expect(container.querySelectorAll('table')).toHaveLength(3)
    expect(container.querySelector(TABLE_SELECTOR)).toBeNull()
  })

  it('keeps a bordered (mate) bubble\'s table inside its card', () => {
    // A crewmate's chat draws the reply as a bordered card via bubbleClassName;
    // a table breaking out of it paints past the card's edges.
    const { container } = render(<div className="chat-message-body"><AssistantMessage content={TABLE} isStreaming={false} bubbleClassName="bg-card border" /></div>)
    expect(container.querySelector('.message-bubble')).toHaveAttribute('data-bordered')
    expect(container.querySelector('.markdown-table')).not.toBeNull()
    expect(container.querySelector(TABLE_SELECTOR)).toBeNull()
  })

  it('leaves raw messages and standalone markdown outside the breakout selector', () => {
    const { container } = render(<>
      <MarkdownRenderer content={TABLE} />
      <MarkdownRenderer content={TABLE} rawMode />
    </>)
    expect(container.querySelectorAll('table')).toHaveLength(1)
    expect(container.querySelector(TABLE_SELECTOR)).toBeNull()
  })

  it('sizes against the published pane width, never an inline-size query container', () => {
    // The scroller must not become a containing block that could trap
    // McpAppFrame's in-place `position: fixed` full-screen sheet, so the width
    // reaches the tables as an inherited property, not via a query container.
    expect(css).not.toMatch(/\.chat-container\s*\{[^}]*container(?:-type|-name)?\s*:/)
    expect(css).not.toContain('@container chat-transcript')
    expect(css).toContain(`.chat-container ${TABLE_SELECTOR}[data-expanded] {`)
    expect(css).toContain(`width: max(100%, calc(var(${PANE_WIDTH_PROPERTY}, 100%) - 80px))`)
    expect(css).toContain(`margin-inline: min(0px, calc((100% - (var(${PANE_WIDTH_PROPERTY}, 100%) - 80px)) / 2))`)
  })
})

describe('transcript scroll shell pane width', () => {
  class FakeResizeObserver {
    /** The pane-width observer: the first one the shell creates (its slide
     *  anchor makes another). */
    static instance: FakeResizeObserver | undefined
    disconnected = false
    constructor(readonly callback: ResizeObserverCallback) { FakeResizeObserver.instance ??= this }
    observe() {}
    disconnect() { this.disconnected = true }
    fire() { this.callback([], this as unknown as ResizeObserver) }
  }
  let paneWidth = 1220
  let originalResizeObserver: typeof ResizeObserver | undefined
  let clientWidthDescriptor: PropertyDescriptor | undefined

  beforeEach(() => {
    paneWidth = 1220
    FakeResizeObserver.instance = undefined
    originalResizeObserver = globalThis.ResizeObserver
    globalThis.ResizeObserver = FakeResizeObserver as unknown as typeof ResizeObserver
    clientWidthDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientWidth')
    Object.defineProperty(HTMLElement.prototype, 'clientWidth', { configurable: true, get: () => paneWidth })
  })
  afterEach(() => {
    globalThis.ResizeObserver = originalResizeObserver as typeof ResizeObserver
    if (clientWidthDescriptor) Object.defineProperty(HTMLElement.prototype, 'clientWidth', clientWidthDescriptor)
    else delete (HTMLElement.prototype as { clientWidth?: number }).clientWidth
  })

  function Shell({ widened = false }: { widened?: boolean }) {
    const scrollerRef = useRef<HTMLDivElement | null>(null)
    const topSentinelRef = useRef<HTMLDivElement | null>(null)
    const bottomSentinelRef = useRef<HTMLDivElement | null>(null)
    return (
      <TranscriptScrollShell scrollerRef={scrollerRef} onScroll={() => {}}
        virt={{ topSentinelRef, bottomSentinelRef, offsetBefore: 0, offsetAfter: 0 }}>
        <div data-testid="row" />
        {widened && <div className="markdown-table" data-expanded="" />}
      </TranscriptScrollShell>
    )
  }

  it('publishes the scroller clientWidth, then the resized width once it rests', () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const { container, unmount } = render(<Shell />)
    const scroller = container.querySelector<HTMLElement>('.chat-container')!
    // The observer's first delivery, which a browser makes after its first
    // layout, publishes the starting width.
    act(() => { FakeResizeObserver.instance?.fire() })
    expect(scroller.style.getPropertyValue(PANE_WIDTH_PROPERTY)).toBe('1220px')
    // Inheritance down to the rows and the measure farm is a browser fact jsdom
    // does not model; scripts/capture-chat-table-breakout.mjs measures it.

    // A panel that opens with a click resizes the scroller on every frame of
    // its tween. No widened table is mounted, so nothing reads the property:
    // publishing each frame would only restyle the whole transcript.
    for (const w of [1180, 1100, 1000]) {
      act(() => { paneWidth = w; FakeResizeObserver.instance?.fire(); vi.advanceTimersByTime(16) })
      expect(scroller.style.getPropertyValue(PANE_WIDTH_PROPERTY)).toBe('1220px')
    }
    act(() => { vi.advanceTimersByTime(PANE_WIDTH_REST_MS) })
    expect(scroller.style.getPropertyValue(PANE_WIDTH_PROPERTY)).toBe('1000px')

    // A publish still waiting when the shell goes is dropped with it.
    act(() => { paneWidth = 900; FakeResizeObserver.instance?.fire() })
    unmount()
    expect(FakeResizeObserver.instance?.disconnected).toBe(true)
    act(() => { vi.advanceTimersByTime(PANE_WIDTH_REST_MS) })
    expect(scroller.style.getPropertyValue(PANE_WIDTH_PROPERTY)).toBe('1000px')
  })

  it('follows every resize while a widened table is mounted', () => {
    const { container } = render(<Shell widened />)
    const scroller = container.querySelector<HTMLElement>('.chat-container')!
    // The widened table reads the property, so it must reflow with the pane.
    for (const w of [1180, 1100, 1000]) {
      act(() => { paneWidth = w; FakeResizeObserver.instance?.fire() })
      expect(scroller.style.getPropertyValue(PANE_WIDTH_PROPERTY)).toBe(`${w}px`)
    }
  })

  it('holds the width while a side panel slides and publishes the final one when it rests', () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const { container } = render(<Shell />)
    const scroller = container.querySelector<HTMLElement>('.chat-container')!
    act(() => { FakeResizeObserver.instance?.fire() })
    // A resize still waiting to rest when the slide starts must not publish
    // in the middle of it.
    act(() => { paneWidth = 1200; FakeResizeObserver.instance?.fire() })
    const end = beginPanelSlide()
    try {
      // Every frame of a slide resizes the scroller: an inherited property set
      // on each one restyled the whole transcript per frame.
      for (const w of [1180, 1100, 1010]) {
        act(() => { paneWidth = w; FakeResizeObserver.instance?.fire(); vi.advanceTimersByTime(PANE_WIDTH_REST_MS) })
        expect(scroller.style.getPropertyValue(PANE_WIDTH_PROPERTY)).toBe('1220px')
      }
    } finally {
      act(() => { end() })
    }
    expect(scroller.style.getPropertyValue(PANE_WIDTH_PROPERTY)).toBe('1010px')
    // Resting again: a resize publishes once the width holds still.
    act(() => { paneWidth = 990; FakeResizeObserver.instance?.fire(); vi.advanceTimersByTime(PANE_WIDTH_REST_MS) })
    expect(scroller.style.getPropertyValue(PANE_WIDTH_PROPERTY)).toBe('990px')
  })

  it('publishes the first real width at once when the pane was hidden from the start', () => {
    paneWidth = 0
    const { container } = render(<Shell />)
    const scroller = container.querySelector<HTMLElement>('.chat-container')!
    act(() => { FakeResizeObserver.instance?.fire() })
    expect(scroller.style.getPropertyValue(PANE_WIDTH_PROPERTY)).toBe('')
    act(() => { paneWidth = 1220; FakeResizeObserver.instance?.fire() })
    expect(scroller.style.getPropertyValue(PANE_WIDTH_PROPERTY)).toBe('1220px')
  })

  it('keeps the width when the pane is hidden before the slide or the rest it waits for is over', () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const { container } = render(<Shell />)
    const scroller = container.querySelector<HTMLElement>('.chat-container')!
    act(() => { FakeResizeObserver.instance?.fire() })
    // A slide has queued the publish when a switch to another Crew hides the pane.
    const end = beginPanelSlide()
    try {
      act(() => { paneWidth = 1100; FakeResizeObserver.instance?.fire() })
      act(() => { paneWidth = 0; FakeResizeObserver.instance?.fire() })
    } finally {
      act(() => { end() })
    }
    expect(scroller.style.getPropertyValue(PANE_WIDTH_PROPERTY)).toBe('1220px')
    // The same for a width that was still to rest.
    act(() => { paneWidth = 1000; FakeResizeObserver.instance?.fire() })
    act(() => { paneWidth = 0; vi.advanceTimersByTime(PANE_WIDTH_REST_MS) })
    expect(scroller.style.getPropertyValue(PANE_WIDTH_PROPERTY)).toBe('1220px')
    act(() => { paneWidth = 1100; FakeResizeObserver.instance?.fire(); vi.advanceTimersByTime(PANE_WIDTH_REST_MS) })
    expect(scroller.style.getPropertyValue(PANE_WIDTH_PROPERTY)).toBe('1100px')
  })
})

it('colon-scopes chat heights by width without changing scroll-anchor identity', () => {
  const main = chatPageSource()
  const shared = readFileSync(resolve(here, '../chat-core/transcript/VirtualTranscript.tsx'), 'utf8')
  for (const host of [main, shared]) {
    // Colon-delimited: storageGc attributes `vc_heights_<scope>` to the session
    // before the first ':' — see chatTableHeightScope.test.tsx for the GC round trip.
    expect(host).toMatch(/`\$\{[^}]+\}:tables1(?::w|:\$\{)/)
  }
  expect(css).toContain('display: flow-root;')
})
