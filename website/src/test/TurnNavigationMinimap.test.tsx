import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import TurnNavigationMinimap, {
  bucketTurns,
  markerPosition,
  pointerToTurnIndex,
  shortenTurnPreview,
} from '../pages/chat/TurnNavigationMinimap'
import type { ChatSection } from '../hooks/useChatNavigation'

function section(id: string, displayIdx: number, prompt: string, response: string): ChatSection {
  return { id, label: prompt, prompt, response, msgIdx: displayIdx, displayIdx }
}

const ITEMS: ChatSection[] = [
  section('one', 1, 'First prompt', 'First response'),
  section('two', 4, 'Second prompt', 'Second response'),
  section('three', 7, 'Third prompt', ''),
]

function rect(top: number, bottom: number, left = 100, width = 900): DOMRect {
  return { top, bottom, left, right: left + width, width, height: bottom - top, x: left, y: top, toJSON: () => ({}) }
}

/** Hover a rail position and wait out the first-open delay. */
async function hover(button: HTMLElement, clientY: number) {
  fireEvent.mouseMove(button, { clientY })
  await waitFor(() => expect(screen.getByRole('tooltip')).toBeInTheDocument())
}

function buildScroller() {
  const scroller = document.createElement('div')
  Object.defineProperty(scroller, 'clientWidth', { configurable: true, value: 1100 })
  scroller.getBoundingClientRect = () => rect(0, 600, 0, 1100)
  const rowRects = [rect(80, 180), rect(240, 340), rect(700, 800)]
  ITEMS.forEach((item, index) => {
    const row = document.createElement('div')
    row.dataset.displayIndex = String(item.displayIdx)
    row.getBoundingClientRect = () => rowRects[index]
    scroller.append(row)
  })
  document.body.append(scroller)
  return scroller
}

describe('TurnNavigationMinimap', () => {
  it('maps marker and pointer positions proportionally', () => {
    expect(markerPosition(0, 5)).toBe(0)
    expect(markerPosition(2, 5)).toBe(0.5)
    expect(markerPosition(4, 5)).toBe(1)
    expect(pointerToTurnIndex(100, 100, 400, 5)).toBe(0)
    expect(pointerToTurnIndex(300, 100, 400, 5)).toBe(2)
    expect(pointerToTurnIndex(500, 100, 400, 5)).toBe(4)
  })

  it('previews markdown as plain text: images by alt, links by label, no heading/fence/emphasis syntax', () => {
    expect(shortenTurnPreview('![screenshot](/p/a.png)', 40)).toBe('screenshot')
    expect(shortenTurnPreview('![](/p/a.png) look', 40)).toBe('look')
    expect(shortenTurnPreview('## Plan\n- **bold** step with [a link](https://x.y)\n```ts\ncode\n```', 80)).toBe('Plan bold step with a link code')
    expect(shortenTurnPreview('## Plan\n\n1. `first` step', 40)).toBe('Plan · first step')
  })

  it('shortens previews at a word boundary with three dots', () => {
    expect(shortenTurnPreview('short preview', 32)).toBe('short preview')
    expect(shortenTurnPreview('update the rfc to address the fable review findings', 35))
      .toBe('update the rfc to address the...')
    expect(shortenTurnPreview('abcdefghijklmnopqrstuvwxyz', 12)).toBe('abcdefghi...')
  })

  it('highlights on-screen turns and navigates by pointer', async () => {
    const scroller = buildScroller()
    const onNavigate = vi.fn()
    const view = render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={onNavigate} />)

    const button = await screen.findByRole('button')
    button.getBoundingClientRect = () => rect(100, 300, 8, 40)
    await waitFor(() => {
      const markers = screen.getAllByTestId('turn-navigation-marker')
      // Turns 1 and 2 are on screen and read as text; the rest is one gray.
      expect(markers.map(m => m.dataset.inView)).toEqual(['true', 'true', 'false'])
      expect(markers[0].style.background).toBe('var(--text)')
      expect(markers[1].style.background).toBe('var(--text)')
      expect(markers[2].style.background).toBe('var(--border)')
      expect(markers.map(marker => marker.style.width)).toEqual(['10px', '10px', '10px'])
    })

    await hover(button, 200)
    expect(screen.getByRole('tooltip')).toHaveTextContent('Second prompt')
    expect(screen.getByRole('tooltip')).toHaveTextContent('Second response')
    // Fisheye: the scrubbed marker grows, neighbours taper off — and the
    // in-view highlight yields so the wave is the only lit element.
    const markers = screen.getAllByTestId('turn-navigation-marker')
    expect(markers[1].style.width).toBe('26px')
    expect(markers[0].style.width).toBe('20px')
    expect(markers[2].style.width).toBe('20px')
    expect(markers[1].style.background).toBe('var(--text)')
    expect(markers[0].style.background).toBe('var(--muted)')
    fireEvent.click(button)
    expect(onNavigate).toHaveBeenCalledWith(4)
    view.unmount()
  })

  // The top-down shell pays the composer dock's band as the scroller's top
  // padding and marks the layout with a `[data-vc-leading]` child. With a
  // 250px band, turn 1 (80 to 180) is wholly under the dock and turn 2 (240 to
  // 340) shows below it.
  function dockedScroller(topDown: boolean) {
    const scroller = buildScroller()
    scroller.style.paddingTop = '250px'
    if (topDown) {
      const leading = document.createElement('div')
      leading.setAttribute('data-vc-leading', '')
      scroller.prepend(leading)
    }
    return scroller
  }

  it('top-down layout: a turn wholly under the composer dock is not highlighted as on screen', async () => {
    const scroller = dockedScroller(true)
    const view = render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} />)
    await screen.findByRole('button')
    await waitFor(() => {
      expect(screen.getAllByTestId('turn-navigation-marker').map(m => m.dataset.inView)).toEqual(['false', 'true', 'false'])
    })
    view.unmount()
    scroller.remove()
  })

  it("bottom layout: a host's top padding does not hide a turn from the visible set, as on main", async () => {
    const scroller = dockedScroller(false)
    const view = render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} />)
    await screen.findByRole('button')
    await waitFor(() => {
      expect(screen.getAllByTestId('turn-navigation-marker').map(m => m.dataset.inView)).toEqual(['true', 'true', 'false'])
    })
    view.unmount()
    scroller.remove()
  })

  it('re-measures on row mutations but not on streamed text inside a row', async () => {
    const scroller = buildScroller()
    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} />)
    await screen.findByRole('button')
    for (let i = 0; i < 4; i++) await new Promise(resolve => setTimeout(resolve, 20))
    const raf = vi.spyOn(window, 'requestAnimationFrame')
    const row = scroller.querySelector<HTMLElement>('[data-display-index]')!
    row.append(document.createTextNode('streamed token'))
    row.append(document.createElement('span'))
    await new Promise(resolve => setTimeout(resolve, 20))
    expect(raf).not.toHaveBeenCalled()
    const newRow = document.createElement('div')
    newRow.dataset.displayIndex = '9'
    scroller.append(newRow)
    await new Promise(resolve => setTimeout(resolve, 20))
    expect(raf).toHaveBeenCalled()
    raf.mockRestore()
  })

  it('a new items array with the same display indexes (a streamed token) does not re-subscribe or re-measure', async () => {
    const scroller = buildScroller()
    const onNavigate = vi.fn()
    const scrollerRef = { current: scroller }
    const view = render(<TurnNavigationMinimap items={ITEMS} scrollerRef={scrollerRef} onNavigate={onNavigate} />)
    await screen.findByRole('button')
    for (let i = 0; i < 4; i++) await new Promise(resolve => setTimeout(resolve, 20))
    const raf = vi.spyOn(window, 'requestAnimationFrame')
    const addListener = vi.spyOn(scroller, 'addEventListener')
    const streamed = ITEMS.map(item => ({ ...item, response: `${item.response} more` }))
    view.rerender(<TurnNavigationMinimap items={streamed} scrollerRef={scrollerRef} onNavigate={onNavigate} />)
    await new Promise(resolve => setTimeout(resolve, 20))
    expect(raf).not.toHaveBeenCalled()
    expect(addListener).not.toHaveBeenCalled()
    raf.mockRestore(); addListener.mockRestore()
  })

  it('hover-intent gate: a graze never opens the card, a settled hover opens at the latest position, open tracking is instant', async () => {
    const scroller = buildScroller()
    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} />)
    const button = await screen.findByRole('button')
    button.getBoundingClientRect = () => rect(100, 300, 8, 28)
    expect(button.className).toContain('w-7')
    // A graze — enter then leave inside the intent window — never flashes the card.
    fireEvent.mouseMove(button, { clientY: 200 })
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.mouseLeave(button)
    await new Promise(resolve => setTimeout(resolve, 150))
    expect(screen.queryByRole('tooltip')).toBeNull()
    // A settled hover opens after the gate — at the LATEST hovered position
    // (movement retargets the pending open without restarting the countdown).
    fireEvent.mouseMove(button, { clientY: 100 })
    fireEvent.mouseMove(button, { clientY: 200 })
    await waitFor(() => expect(screen.getByRole('tooltip')).toHaveTextContent('Second prompt'))
    // Once open, moving tracks instantly.
    fireEvent.mouseMove(button, { clientY: 300 })
    expect(screen.getByRole('tooltip')).toHaveTextContent('Third prompt')
    // Leaving the rail closes it after the short grace period.
    fireEvent.mouseLeave(button)
    await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull())
  })

  it('caps a dense session at 45 markers with even bucketing and a dedicated last tick', async () => {
    const scroller = buildScroller()
    const onNavigate = vi.fn()
    const dense = Array.from({ length: 80 }, (_, i) => section(`t${i}`, i * 3 + 1, `Prompt ${i}`, ''))
    render(<TurnNavigationMinimap items={dense} scrollerRef={{ current: scroller }} onNavigate={onNavigate} />)
    const button = await screen.findByRole('button')
    button.getBoundingClientRect = () => rect(100, 300, 8, 40)
    // (The rail's `min(calc(100% - 8px), ...)` height is CSS jsdom cannot parse; placement is what is asserted here.)
    const markers = screen.getAllByTestId('turn-navigation-marker')
    expect(markers).toHaveLength(45)
    expect(markers[1].style.top).toBe(`${(1 / 44) * 100}%`)
    // The newest turn always keeps its own dedicated final tick.
    expect(markers[44].dataset.targetDisplayIndex).toBe(String(79 * 3 + 1))
    act(() => button.focus())
    fireEvent.keyDown(button, { key: 'End' })
    fireEvent.keyDown(button, { key: 'Enter' })
    expect(onNavigate).toHaveBeenLastCalledWith(79 * 3 + 1)
    // A body tick jumps to its bucket's first turn: bucket 1 starts at
    // floor(1 * 79/44) = turn 1 (displayIdx 4).
    fireEvent.keyDown(button, { key: 'Home' })
    fireEvent.keyDown(button, { key: 'ArrowDown' })
    fireEvent.keyDown(button, { key: 'Enter' })
    expect(onNavigate).toHaveBeenLastCalledWith(Math.floor(79 / 44) * 3 + 1)
  })

  it('one marker per turn under the cap; bucketTurns keeps coverage contiguous past it', () => {
    expect(bucketTurns(3)).toEqual([
      { first: 0, size: 1 },
      { first: 1, size: 1 },
      { first: 2, size: 1 },
    ])
    const buckets = bucketTurns(150)
    expect(buckets).toHaveLength(45)
    expect(buckets[44]).toEqual({ first: 149, size: 1 })
    // Body buckets tile the older history without gaps.
    for (let b = 1; b < 44; b++) {
      expect(buckets[b].first).toBe(buckets[b - 1].first + buckets[b - 1].size)
    }
    expect(buckets[43].first + buckets[43].size).toBe(149)
  })

  it('press-and-drag scrubs the chat live with instant scrolls and suppresses the trailing click', async () => {
    const scroller = buildScroller()
    const onNavigate = vi.fn()
    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={onNavigate} />)
    const button = await screen.findByRole('button')
    button.getBoundingClientRect = () => rect(100, 300, 8, 40)
    // Pointer-down bypasses the hover-intent delay: the card opens immediately.
    fireEvent.pointerDown(button, { button: 0, pointerId: 1, clientY: 100 })
    expect(screen.getByRole('tooltip')).toHaveTextContent('First prompt')
    fireEvent.pointerMove(button, { pointerId: 1, clientY: 200 })
    expect(onNavigate).toHaveBeenLastCalledWith(4, { instant: true })
    fireEvent.pointerMove(button, { pointerId: 1, clientY: 300 })
    expect(onNavigate).toHaveBeenLastCalledWith(7, { instant: true })
    fireEvent.pointerUp(button, { pointerId: 1 })
    // The chat already followed the pointer — the derived trailing click must
    // not fire a second (smooth) jump at the same target.
    fireEvent.click(button, { detail: 1, clientY: 300 })
    expect(onNavigate).toHaveBeenCalledTimes(2)
    // The suppression is one-shot: the next plain click navigates again.
    fireEvent.click(button, { detail: 1, clientY: 300 })
    expect(onNavigate).toHaveBeenCalledTimes(3)
  })

  it('a plain click (full pointer sequence, no drag) still navigates and never takes pointer capture', async () => {
    const scroller = buildScroller()
    const onNavigate = vi.fn()
    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={onNavigate} />)
    const button = await screen.findByRole('button')
    button.getBoundingClientRect = () => rect(100, 300, 8, 40)
    const capture = vi.fn()
    ;(button as HTMLElement & { setPointerCapture: typeof capture }).setPointerCapture = capture
    fireEvent.pointerDown(button, { button: 0, pointerId: 1, clientY: 300 })
    fireEvent.pointerUp(button, { pointerId: 1 })
    fireEvent.click(button, { detail: 1, clientY: 300 })
    expect(onNavigate).toHaveBeenCalledWith(7)
    expect(capture).not.toHaveBeenCalled()
  })

  it('the preview card shows faint neighbour titles and a position meta row with relative time', async () => {
    const scroller = buildScroller()
    const twoHoursAgo = new Date(Date.now() - 2 * 3600_000).toISOString()
    const stamped = ITEMS.map(item => ({ ...item, ts: twoHoursAgo }))
    render(<TurnNavigationMinimap items={stamped} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} />)
    const button = await screen.findByRole('button')
    button.getBoundingClientRect = () => rect(100, 300, 8, 40)
    await hover(button, 200)
    const neighbours = screen.getAllByTestId('turn-navigation-preview-neighbor')
    // Each neighbour line carries its #n index chip before the title.
    expect(neighbours.map(n => n.textContent)).toEqual(['#1First prompt', '#3Third prompt'])
    const meta = screen.getByTestId('turn-navigation-preview-meta')
    expect(meta.textContent).toContain('Turn 2 of 3')
    expect(meta.textContent).toContain('2h ago')
    // An edge turn has only one neighbour.
    fireEvent.mouseMove(button, { clientY: 100 })
    expect(screen.getAllByTestId('turn-navigation-preview-neighbor')).toHaveLength(1)
  })

  it("a bucketed marker's meta row names the span it covers", async () => {
    const scroller = buildScroller()
    const dense = Array.from({ length: 89 }, (_, i) => section(`t${i}`, i * 3 + 1, `Prompt ${i}`, ''))
    render(<TurnNavigationMinimap items={dense} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} />)
    const button = await screen.findByRole('button')
    button.getBoundingClientRect = () => rect(100, 300, 8, 40)
    act(() => button.focus())
    fireEvent.keyDown(button, { key: 'Home' })
    // Bucket 0 of 89 turns over 44 body ticks covers exactly 2 turns.
    expect(screen.getByTestId('turn-navigation-preview-meta').textContent).toContain('Turns 1\u20132 of 89')
  })

  it('a mounted reply row keeps its turn highlighted after the prompt row scrolls away', async () => {
    const scroller = buildScroller()
    // Replace the fixture rows: only a reply row of turn two (display index 5) is on screen.
    scroller.querySelectorAll<HTMLElement>('[data-display-index]').forEach(row => row.remove())
    const reply = document.createElement('div')
    reply.dataset.displayIndex = '5'
    reply.getBoundingClientRect = () => rect(100, 300)
    scroller.append(reply)
    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} />)
    await screen.findByRole('button')
    await waitFor(() => {
      const markers = screen.getAllByTestId('turn-navigation-marker')
      expect(markers.map(m => m.dataset.inView)).toEqual(['false', 'true', 'false'])
    })
  })

  it('focus alone does not open the card; the first Arrow reveals the last on-screen turn', async () => {
    const scroller = buildScroller()
    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} />)
    const button = await screen.findByRole('button')
    button.getBoundingClientRect = () => rect(100, 300, 8, 28)
    for (let i = 0; i < 4; i++) await new Promise(resolve => setTimeout(resolve, 20))
    act(() => button.focus())
    expect(screen.queryByRole('tooltip')).toBeNull()
    // Rows for turns 1 and 2 are on screen in the fixture; browsing starts at turn 2.
    fireEvent.keyDown(button, { key: 'ArrowDown' })
    expect(screen.getByRole('tooltip')).toHaveTextContent('Second prompt')
    fireEvent.keyDown(button, { key: 'ArrowDown' })
    expect(screen.getByRole('tooltip')).toHaveTextContent('Third prompt')
  })

  it('announces keyboard selection through a live region only while focused', async () => {
    const scroller = buildScroller()
    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} />)
    const button = await screen.findByRole('button')
    button.getBoundingClientRect = () => rect(100, 300, 8, 40)
    const live = screen.getByTestId('turn-navigation-minimap').querySelector('[aria-live="polite"]')!
    await hover(button, 200)
    expect(live).toHaveTextContent('')
    act(() => button.focus())
    fireEvent.keyDown(button, { key: 'ArrowDown' })
    expect(live.textContent).toContain('Third prompt')
    fireEvent.blur(button)
    expect(live).toHaveTextContent('')
  })

  it('uses one keyboard target for Arrow, Home, End, Enter, Space, and Escape', async () => {
    const scroller = buildScroller()
    const onNavigate = vi.fn()
    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={onNavigate} />)
    const button = await screen.findByRole('button')
    button.getBoundingClientRect = () => rect(100, 300, 8, 40)

    act(() => button.focus())
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.keyDown(button, { key: 'Home' })
    expect(screen.getByRole('tooltip')).toHaveTextContent('First prompt')
    fireEvent.keyDown(button, { key: 'End' })
    expect(screen.getByRole('tooltip')).toHaveTextContent('Third prompt')
    fireEvent.keyDown(button, { key: 'Enter' })
    expect(onNavigate).toHaveBeenLastCalledWith(7)
    fireEvent.keyDown(button, { key: 'Home' })
    fireEvent.keyDown(button, { key: ' ' })
    expect(onNavigate).toHaveBeenLastCalledWith(1)
    fireEvent.keyDown(button, { key: 'Escape' })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('below the md breakpoint the CSS hides the rail and no markers render', async () => {
    const original = Object.getOwnPropertyDescriptor(window, 'innerWidth')
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 700 })
    const scroller = buildScroller() // pane itself is wide enough — the viewport is what is narrow
    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} />)
    for (let i = 0; i < 4; i++) await new Promise(resolve => setTimeout(resolve, 20))
    expect(screen.queryByTestId('turn-navigation-minimap')).toBeNull()
    if (original) Object.defineProperty(window, 'innerWidth', original)
  })

  it('windowed rail says "loaded" in the aria label and the meta row', async () => {
    const scroller = buildScroller()
    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} windowed />)
    const button = await screen.findByRole('button')
    button.getBoundingClientRect = () => rect(100, 300, 8, 40)
    act(() => button.focus())
    fireEvent.keyDown(button, { key: 'Home' })
    expect(button.getAttribute('aria-label')).toContain('Turn 1 of 3 loaded')
    expect(screen.getByTestId('turn-navigation-preview-meta').textContent).toContain('Turn 1 of 3 loaded')
  })

  it('a bucketed marker on a windowed rail keeps the "loaded" disclosure', async () => {
    const scroller = buildScroller()
    const dense = Array.from({ length: 89 }, (_, i) => section(`t${i}`, i * 3 + 1, `Prompt ${i}`, ''))
    render(<TurnNavigationMinimap items={dense} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} windowed />)
    const button = await screen.findByRole('button')
    button.getBoundingClientRect = () => rect(100, 300, 8, 40)
    act(() => button.focus())
    fireEvent.keyDown(button, { key: 'Home' })
    expect(screen.getByTestId('turn-navigation-preview-meta').textContent).toContain('Turns 1\u20132 of 89 loaded')
    expect(button.getAttribute('aria-label')).toContain('Turns 1\u20132 of 89 loaded')
  })

  it('the right-edge rail replaces the native scrollbar while shown and restores it on unmount', async () => {
    const scroller = buildScroller()
    const view = render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} side="right" />)
    await screen.findByRole('button')
    await waitFor(() => expect(scroller.style.scrollbarWidth).toBe('none'))
    view.unmount()
    expect(scroller.style.scrollbarWidth).toBe('')
  })

  it('the left rail (default) never touches the native scrollbar', async () => {
    const scroller = buildScroller()
    const view = render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} />)
    await screen.findByRole('button')
    // Never assigned at all — jsdom reads an untouched property as undefined.
    expect(scroller.style.scrollbarWidth || '').toBe('')
    view.unmount()
    expect(scroller.style.scrollbarWidth || '').toBe('')
  })

  it('below the md breakpoint a right-edge rail is hidden and the native scrollbar stays', async () => {
    const original = Object.getOwnPropertyDescriptor(window, 'innerWidth')
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 700 })
    const scroller = buildScroller() // pane itself is wide enough — the viewport is what is narrow
    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} side="right" />)
    for (let i = 0; i < 4; i++) await new Promise(resolve => setTimeout(resolve, 20))
    expect(screen.queryByTestId('turn-navigation-minimap')).toBeNull()
    expect(scroller.style.scrollbarWidth || '').toBe('')
    if (original) Object.defineProperty(window, 'innerWidth', original)
  })

  it('does not render for one turn or without a safe left gutter', async () => {
    const scroller = buildScroller()
    const first = render(<TurnNavigationMinimap items={ITEMS.slice(0, 1)} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} />)
    expect(screen.queryByTestId('turn-navigation-minimap')).toBeNull()
    first.unmount()

    Object.defineProperty(scroller, 'clientWidth', { configurable: true, value: 500 })
    const raf = vi.spyOn(window, 'requestAnimationFrame')
    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} />)
    for (let i = 0; i < 4; i++) await new Promise(resolve => setTimeout(resolve, 20))
    expect(screen.queryByTestId('turn-navigation-minimap')).toBeNull()
    // Hidden rail: the initial measure frame runs once and does not reschedule itself.
    const frames = raf.mock.calls.length
    for (let i = 0; i < 3; i++) await new Promise(resolve => setTimeout(resolve, 20))
    expect(raf.mock.calls.length).toBe(frames)
    raf.mockRestore()
  })

  it('measures the constrained child of a full-width grouped-turn wrapper', async () => {
    const scroller = buildScroller()
    const first = scroller.querySelector<HTMLElement>('[data-display-index]')!
    first.getBoundingClientRect = () => rect(80, 180, 0, 1100)
    const constrained = document.createElement('div')
    constrained.dataset.contentColumn = ''
    constrained.getBoundingClientRect = () => rect(80, 180, 100, 900)
    first.append(constrained)

    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} />)
    expect(await screen.findByTestId('turn-navigation-minimap')).toBeInTheDocument()
  })

  it('keeps selection on the same turn across prepends and closes it when removed', async () => {
    const scroller = buildScroller()
    const onNavigate = vi.fn()
    const view = render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={onNavigate} />)
    const button = await screen.findByRole('button')
    button.getBoundingClientRect = () => rect(100, 300, 8, 40)
    act(() => button.focus())
    fireEvent.keyDown(button, { key: 'Home' })
    fireEvent.keyDown(button, { key: 'ArrowDown' })
    expect(screen.getByRole('tooltip')).toHaveTextContent('Second prompt')

    const prepended = [section('zero', 0, 'Earlier prompt', ''), ...ITEMS]
    view.rerender(<TurnNavigationMinimap items={prepended} scrollerRef={{ current: scroller }} onNavigate={onNavigate} />)
    expect(screen.getByRole('tooltip')).toHaveTextContent('Second prompt')

    view.rerender(<TurnNavigationMinimap items={prepended.filter(item => item.id !== 'two')} scrollerRef={{ current: scroller }} onNavigate={onNavigate} />)
    await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull())
    fireEvent.click(button)
    expect(onNavigate).toHaveBeenCalled()
  })

  it('does not mount the hover rail for coarse pointers', async () => {
    const original = window.matchMedia
    window.matchMedia = vi.fn().mockReturnValue({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })
    const scroller = buildScroller()
    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} />)
    await new Promise(resolve => requestAnimationFrame(resolve))
    expect(screen.queryByTestId('turn-navigation-minimap')).toBeNull()
    window.matchMedia = original
  })
})

describe('TurnNavigationMinimap in the top-down layout (turns newest first)', () => {
  // Screen order: marker i is turn `count - i`, so the top marker is the newest
  // turn. Its message index says so: the newest prompt is the latest message.
  const newestFirst = (count: number) => Array.from({ length: count }, (_, i) => ({
    ...section(`t${count - i}`, i * 3 + 1, `Prompt ${count - i}`, ''),
    msgIdx: (count - i) * 3,
  }))

  async function renderRail(count: number, windowed = false, items: ChatSection[] = newestFirst(count)) {
    const scroller = buildScroller()
    render(<TurnNavigationMinimap items={items} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} windowed={windowed} newestFirst />)
    const button = await screen.findByRole('button')
    button.getBoundingClientRect = () => rect(100, 300, 8, 40)
    act(() => button.focus())
    return button
  }

  it('labels the top marker as the newest turn and the bottom marker as turn 1', async () => {
    const button = await renderRail(12)
    fireEvent.keyDown(button, { key: 'Home' })
    expect(button.getAttribute('aria-label')).toBe('Turn 12 of 12: Prompt 12')
    // The active title, its one neighbour (the turn below it) and the meta row.
    expect(screen.getByRole('tooltip').textContent).toBe('#12Prompt 12#11Prompt 11Turn 12 of 12')
    fireEvent.keyDown(button, { key: 'End' })
    expect(button.getAttribute('aria-label')).toBe('Turn 1 of 12: Prompt 1')
    expect(screen.getByRole('tooltip').textContent).toBe('#2Prompt 2#1Prompt 1Turn 1 of 12')
  })

  it('counts loaded turns from the oldest loaded one on a windowed rail', async () => {
    const button = await renderRail(12, true)
    fireEvent.keyDown(button, { key: 'Home' })
    expect(button.getAttribute('aria-label')).toBe('Turn 12 of 12 loaded: Prompt 12')
    expect(screen.getByTestId('turn-navigation-preview-meta').textContent).toBe('Turn 12 of 12 loaded')
    fireEvent.keyDown(button, { key: 'End' })
    expect(screen.getByTestId('turn-navigation-preview-meta').textContent).toBe('Turn 1 of 12 loaded')
  })

  it("a bucketed marker's meta row names its span oldest turn first", async () => {
    const button = await renderRail(89)
    // The newest turn keeps its own top marker; marker 1 of 88 older turns
    // over 44 body ticks covers turns 88 and 87.
    fireEvent.keyDown(button, { key: 'Home' })
    expect(screen.getByTestId('turn-navigation-preview-meta').textContent).toBe('Turn 89 of 89')
    fireEvent.keyDown(button, { key: 'ArrowDown' })
    expect(screen.getByTestId('turn-navigation-preview-meta').textContent).toBe('Turns 87\u201388 of 89')
    expect(screen.getByRole('tooltip').textContent).toContain('#88Prompt 88')
    // The bottom marker is the last body bucket, the mirror of main's first
    // one: it covers the two oldest turns.
    fireEvent.keyDown(button, { key: 'End' })
    expect(screen.getByTestId('turn-navigation-preview-meta').textContent).toBe('Turns 1\u20132 of 89')
  })

  it('numbers a steer by its age, after the prompt it follows inside the newest block', async () => {
    // Screen rows u1, a1, steer, live, u0, a0: the steer stays in u1's block.
    // The turns in screen order are u1 (message 2), the steer (message 4) and
    // u0 (message 0), so they are turns 2, 3 and 1.
    const items = [
      { ...section('u1', 0, 'Prompt 2', ''), msgIdx: 2 },
      { ...section('steer', 2, 'Steer 3', ''), msgIdx: 4 },
      { ...section('u0', 4, 'Prompt 1', ''), msgIdx: 0 },
    ]
    const button = await renderRail(3, false, items)
    fireEvent.keyDown(button, { key: 'Home' })
    expect(button.getAttribute('aria-label')).toBe('Turn 2 of 3: Prompt 2')
    expect(screen.getByRole('tooltip').textContent).toBe('#2Prompt 2#3Steer 3Turn 2 of 3')
    fireEvent.keyDown(button, { key: 'ArrowDown' })
    expect(button.getAttribute('aria-label')).toBe('Turn 3 of 3: Steer 3')
    expect(screen.getByRole('tooltip').textContent).toBe('#2Prompt 2#3Steer 3#1Prompt 1Turn 3 of 3')
    fireEvent.keyDown(button, { key: 'End' })
    expect(button.getAttribute('aria-label')).toBe('Turn 1 of 3: Prompt 1')
  })

  it("a bucketed marker's span covers every turn it holds when a steer breaks the run by age", async () => {
    // 133 turns: the newest keeps the top marker, and the other 132 go three
    // per body tick. Marker 1 holds turn 132, then turn 130 and its steer
    // (turn 131), so its two ends are not the span's ends.
    const count = 133
    const items = Array.from({ length: count }, (_, i) => {
      const n = i === 2 ? 130 : i === 3 ? 131 : count - i
      return { ...section(`t${n}`, i, `Prompt ${n}`, ''), msgIdx: n * 2 }
    })
    const button = await renderRail(count, false, items)
    fireEvent.keyDown(button, { key: 'Home' })
    fireEvent.keyDown(button, { key: 'ArrowDown' })
    expect(screen.getByTestId('turn-navigation-preview-meta').textContent).toBe('Turns 130\u2013132 of 133')
    expect(screen.getByRole('tooltip').textContent).toContain('#132Prompt 132')
  })

  it('bucketTurns mirrors the singleton to screen index 0 when the newest turn comes first', () => {
    const buckets = bucketTurns(90, 0)
    expect(buckets).toHaveLength(45)
    expect(buckets[0]).toEqual({ first: 0, size: 1 })
    // The buckets tile all 90 screen indexes in screen order, with no gap.
    for (let b = 1; b < buckets.length; b++) {
      expect(buckets[b].first).toBe(buckets[b - 1].first + buckets[b - 1].size)
    }
    expect(buckets[44].first + buckets[44].size).toBe(90)
  })

  it('past the cap the top marker is the newest turn alone and jumps to it', async () => {
    const scroller = buildScroller()
    const onNavigate = vi.fn()
    const items = newestFirst(90)
    render(<TurnNavigationMinimap items={items} scrollerRef={{ current: scroller }} onNavigate={onNavigate} newestFirst />)
    const button = await screen.findByRole('button')
    button.getBoundingClientRect = () => rect(100, 300, 8, 40)
    const markers = screen.getAllByTestId('turn-navigation-marker')
    expect(markers).toHaveLength(45)
    expect(markers[0].dataset.targetDisplayIndex).toBe(String(items[0].displayIdx))
    expect(markers[1].dataset.targetDisplayIndex).toBe(String(items[1].displayIdx))
    act(() => button.focus())
    fireEvent.keyDown(button, { key: 'Home' })
    expect(screen.getByTestId('turn-navigation-preview-meta').textContent).toBe('Turn 90 of 90')
    fireEvent.keyDown(button, { key: 'Enter' })
    expect(onNavigate).toHaveBeenLastCalledWith(items[0].displayIdx)
  })

  it('the bottom layout keeps the singleton on the last screen index past the cap, as on main', () => {
    const buckets = bucketTurns(90)
    expect(buckets).toEqual(bucketTurns(90, 89))
    // main's tiling: 44 body ticks over [0, 89), then the last index alone.
    const per = 89 / 44
    const main = Array.from({ length: 44 }, (_, b) => {
      const first = Math.floor(b * per)
      const end = b === 43 ? 89 : Math.floor((b + 1) * per)
      return { first, size: Math.max(1, end - first) }
    })
    expect(buckets).toEqual([...main, { first: 89, size: 1 }])
    expect(buckets).toHaveLength(45)
    expect(buckets[44]).toEqual({ first: 89, size: 1 })
    expect(buckets[0].first).toBe(0)
    for (let b = 1; b < buckets.length; b++) {
      expect(buckets[b].first).toBe(buckets[b - 1].first + buckets[b - 1].size)
    }
  })

  /** Screen order of a top-down chat whose newest turn has two steers: the
   *  prompt (#88) and its steers (#89, #90) at screen indexes 0, 1 and 2,
   *  then the older turns newest first. */
  const steeredTopDown = (count: number) => Array.from({ length: count }, (_, i) => {
    const n = i < 3 ? count - 2 + i : count - i
    return { ...section(`t${n}`, i * 3 + 1, `Prompt ${n}`, ''), msgIdx: n * 3 }
  })

  it('bucketTurns gives the newest steer its own bucket when it sits below its prompt', () => {
    const buckets = bucketTurns(90, 2)
    expect(buckets).toContainEqual({ first: 2, size: 1 })
    expect(buckets).toHaveLength(45)
  })

  it('past the cap in top-down, a marker jumps to the newest steer', async () => {
    const scroller = buildScroller()
    const items = steeredTopDown(90)
    expect(items[2].prompt).toBe('Prompt 90')
    render(<TurnNavigationMinimap items={items} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} newestFirst />)
    await screen.findByRole('button')
    const targets = screen.getAllByTestId('turn-navigation-marker').map((m) => m.dataset.targetDisplayIndex)
    expect(targets).toContain(String(items[2].displayIdx))
  })

  it('bucketTurns with the live index on the last screen index equals main for every count', () => {
    for (let count = 45; count <= 300; count++) {
      const bodyTicks = 44
      const per = (count - 1) / bodyTicks
      const main = count <= 45
        ? Array.from({ length: count }, (_, index) => ({ first: index, size: 1 }))
        : [...Array.from({ length: bodyTicks }, (_, b) => {
          const first = Math.floor(b * per)
          const end = b === bodyTicks - 1 ? count - 1 : Math.floor((b + 1) * per)
          return { first, size: Math.max(1, end - first) }
        }), { first: count - 1, size: 1 }]
      expect(bucketTurns(count, count - 1)).toEqual(main)
      expect(bucketTurns(count)).toEqual(main)
    }
  })

  it('bucketTurns tiles every screen index once with the live index alone, wherever it sits', () => {
    for (const count of [46, 47, 90, 133, 500]) {
      for (const live of [0, 1, Math.floor(count / 2), count - 2, count - 1]) {
        const buckets = bucketTurns(count, live)
        expect(buckets.length).toBeLessThanOrEqual(45)
        expect(buckets[0].first).toBe(0)
        for (let b = 1; b < buckets.length; b++) {
          expect(buckets[b].first).toBe(buckets[b - 1].first + buckets[b - 1].size)
        }
        const last = buckets[buckets.length - 1]
        expect(last.first + last.size).toBe(count)
        expect(buckets.every((b) => b.size >= 1)).toBe(true)
        expect(buckets).toContainEqual({ first: live, size: 1 })
      }
    }
  })
})

/** A top-level assistant table as index.css lets it paint into the row's
 *  gutters: the real wrapper chain under a mounted row, stopping 40px from
 *  each pane edge (the pane is 0..1100) — the band the rail keeps. */
function appendBreakoutTable(row: HTMLElement, top: number, bottom: number): HTMLElement {
  const assistant = document.createElement('div')
  assistant.dataset.role = 'assistant'
  const bubble = document.createElement('div')
  bubble.className = 'message-bubble'
  const scope = document.createElement('div')
  scope.dataset.imageScope = ''
  const stableRoot = document.createElement('div')
  const table = document.createElement('div')
  table.className = 'markdown-table'
  table.getBoundingClientRect = () => rect(top, bottom, 40, 1020)
  stableRoot.append(table); scope.append(stableRoot); bubble.append(scope); assistant.append(bubble); row.append(assistant)
  return table
}

const settle = async () => { for (let i = 0; i < 4; i++) await new Promise(resolve => setTimeout(resolve, 20)) }

describe('TurnNavigationMinimap stays static while breakout tables pass', () => {
  // The clearance lives in index.css (chatTableBreakout.test.tsx pins it):
  // a breakout table never enters the rail's band, so the rail has nothing
  // to yield to and the pane keeps one scrollbar state and one width.
  it.each(['left', 'right'] as const)('%s rail: an on-screen table entering and leaving a mounted row changes neither the rail nor the scrollbar', async (side) => {
    const scroller = buildScroller()
    const rows = scroller.querySelectorAll<HTMLElement>('[data-display-index]')
    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} side={side} />)
    const button = await screen.findByRole('button')
    await settle()
    const scrollbar = scroller.style.scrollbarWidth || ''
    expect(scrollbar).toBe(side === 'right' ? 'none' : '')
    // Second row (240..340) is on screen; the table streams in under the rail.
    const table = appendBreakoutTable(rows[1], 250, 330)
    await settle()
    expect(screen.getByRole('button')).toBe(button)
    expect(scroller.style.scrollbarWidth || '').toBe(scrollbar)
    table.remove()
    await settle()
    expect(screen.getByRole('button')).toBe(button)
    expect(scroller.style.scrollbarWidth || '').toBe(scrollbar)
  })

  it('a table in view does not end a scrub, and releasing the pointer keeps the rail', async () => {
    const scroller = buildScroller()
    const onNavigate = vi.fn()
    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={onNavigate} />)
    const button = await screen.findByRole('button')
    button.getBoundingClientRect = () => rect(100, 300, 8, 28)
    await settle()
    fireEvent.pointerDown(button, { button: 0, pointerId: 1, clientY: 100 })
    fireEvent.pointerMove(button, { pointerId: 1, clientY: 300 })
    expect(onNavigate).toHaveBeenLastCalledWith(7, { instant: true })
    const rows = scroller.querySelectorAll<HTMLElement>('[data-display-index]')
    appendBreakoutTable(rows[1], 250, 330)
    await settle()
    fireEvent.pointerMove(button, { pointerId: 1, clientY: 100 })
    expect(onNavigate).toHaveBeenLastCalledWith(1, { instant: true })
    fireEvent.pointerUp(button, { pointerId: 1 })
    await settle()
    expect(screen.getByRole('button')).toBe(button)
  })

  it('keeps keyboard focus on the rail while a table scrolls under it', async () => {
    const scroller = buildScroller()
    scroller.tabIndex = -1
    render(<TurnNavigationMinimap items={ITEMS} scrollerRef={{ current: scroller }} onNavigate={vi.fn()} />)
    const button = await screen.findByRole('button')
    await settle()
    act(() => button.focus())
    const rows = scroller.querySelectorAll<HTMLElement>('[data-display-index]')
    appendBreakoutTable(rows[1], 250, 330)
    await settle()
    expect(document.activeElement).toBe(button)
  })
})
