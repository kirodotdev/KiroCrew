/**
 * The markdown Edit view's section navigation. Heading work is delivered only
 * through a fake Worker; fake timers own debounce and timeout boundaries.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { render, screen, fireEvent, act, within } from '@testing-library/react'
import type { RefObject } from 'react'
import MarkdownEditOutline, {
  MarkdownPanelOutline,
  RAIL_MAX_HEADINGS,
} from '../components/MarkdownEditOutline'
import type { SourceHeadingsWorkerRequest, SourceHeadingsWorkerResponse } from '../components/markdownSourceHeadings'
import { parseSourceHeadings } from '../components/markdownSourceHeadingParser'
import { firstVisibleLine } from '../pierre/pierreRows'

const EDIT_OUTLINE_PARSE_DELAY_MS = 180
const EDIT_OUTLINE_TIMEOUT_MS = 15_000
const workers: FakeWorker[] = []
let autoRespond = true
let constructorError: Error | null = null
let postMessageError: Error | null = null

class FakeWorker {
  onmessage: ((event: MessageEvent<SourceHeadingsWorkerResponse>) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  onmessageerror: ((event: MessageEvent) => void) | null = null
  readonly requests: SourceHeadingsWorkerRequest[] = []
  terminated = false

  constructor() {
    if (constructorError) throw constructorError
    workers.push(this)
  }

  postMessage(request: SourceHeadingsWorkerRequest) {
    if (postMessageError) throw postMessageError
    this.requests.push(request)
    if (autoRespond) this.respond(request)
  }

  respond(request = this.requests.at(-1), response?: SourceHeadingsWorkerResponse) {
    if (!request || this.terminated) return
    this.onmessage?.({
      data: response ?? parseSourceHeadings(request),
    } as MessageEvent<SourceHeadingsWorkerResponse>)
  }

  emitError() { this.onerror?.(new Event('error')) }
  emitMessageError() { this.onmessageerror?.({ data: null } as MessageEvent) }
  terminate() { this.terminated = true }
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('Worker', FakeWorker)
  workers.length = 0
  autoRespond = true
  constructorError = null
  postMessageError = null
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  document.body.replaceChildren()
})

const SOURCE = ['# Guide', 'a', '## Setup', 'b', 'c', '## Usage', 'd'].join('\n')
const DEEP_SOURCE = ['# Guide', 'a', '## Setup', 'b', '### Build', 'c'].join('\n')

function rect(top: number, height: number): DOMRect {
  return { top, bottom: top + height, height, width: 100, left: 0, right: 100, x: 0, y: top, toJSON: () => ({}) } as DOMRect
}

/** A scroll box holding a Pierre-shaped surface at y=0 with one 20 px row per
 *  line. It scrolls (scrollHeight over its 100 px view) unless `scrollHeight`
 *  says otherwise, since the section bar shows only on a file that scrolls. */
function editorHost(lines: number, { scrollHeight = 1000 }: { scrollHeight?: number } = {}) {
  const host = document.createElement('div')
  const surface = document.createElement('div')
  surface.className = 'pierre-surface'
  surface.getBoundingClientRect = () => rect(0, 100)
  Object.defineProperty(surface, 'scrollHeight', { value: scrollHeight, configurable: true })
  Object.defineProperty(surface, 'clientHeight', { value: 100, configurable: true })
  const file = document.createElement('diffs-container')
  const shadow = file.attachShadow({ mode: 'open' })
  let scrolled = 0
  for (let line = 1; line <= lines; line++) {
    const row = document.createElement('div')
    row.setAttribute('data-line', String(line))
    row.getBoundingClientRect = () => rect((line - 1) * 20 - scrolled, 20)
    shadow.append(row)
  }
  surface.append(file)
  host.append(surface)
  document.body.append(host)
  const scrollTo = (px: number) => { scrolled = px; surface.dispatchEvent(new Event('scroll')) }
  return { scrollTo, ref: { current: host } as RefObject<HTMLElement> }
}

function stubFrames() {
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { cb(0); return 1 })
  vi.stubGlobal('cancelAnimationFrame', () => {})
}

function finishDebounce() {
  act(() => { vi.advanceTimersByTime(EDIT_OUTLINE_PARSE_DELAY_MS) })
}

function renderParsed(content = SOURCE, editor: Parameters<typeof MarkdownEditOutline>[0]['editor'] = null) {
  const h = editorHost(content.split('\n').length)
  const view = render(<MarkdownEditOutline hostRef={h.ref} content={content} editor={editor} />)
  finishDebounce()
  return { h, view }
}

describe('MarkdownEditOutline', () => {
  it('names the heading path of the top line and follows scroll', () => {
    stubFrames()
    const { h } = renderParsed()
    const bar = screen.getByTestId('markdown-edit-section')
    expect([...bar.querySelectorAll('button')].map(b => b.textContent)).toEqual(['Guide'])
    act(() => h.scrollTo(85))
    expect([...bar.querySelectorAll('button')].map(b => b.textContent)).toEqual(['Guide', 'Setup'])
  })

  it('offers the first heading, muted, above the first heading instead of an empty bar', () => {
    stubFrames()
    const jumpToLine = vi.fn()
    const { h } = renderParsed(['intro', 'more intro', '# Guide', 'a', '## Setup', 'b'].join('\n'), { jumpToLine, focus: vi.fn() })
    const bar = screen.getByTestId('markdown-edit-section')
    const first = within(bar).getByRole('button', { name: 'Guide' })
    expect(within(bar).getAllByRole('button')).toHaveLength(1)
    expect(first.className).not.toContain('font-medium')
    fireEvent.click(first)
    expect(jumpToLine).toHaveBeenLastCalledWith(3, undefined, 'top')
    act(() => h.scrollTo(45))
    expect(within(bar).getByRole('button', { name: 'Guide' }).className).toContain('font-medium')
  })

  it('re-reads the top line when the editor content grows without a scroll', () => {
    stubFrames()
    const observed: { target: Element; cb: ResizeObserverCallback }[] = []
    vi.stubGlobal('ResizeObserver', class {
      constructor(private cb: ResizeObserverCallback) {}
      observe(target: Element) { observed.push({ target, cb: this.cb }) }
      disconnect() {}
    })
    const h = editorHost(7)
    const surface = h.ref.current!.querySelector<HTMLElement>('.pierre-surface')!
    // Estimated rows: the view reads as scrolled to the bottom, so the last section shows.
    let scrollHeight = 140
    Object.defineProperty(surface, 'scrollHeight', { get: () => scrollHeight, configurable: true })
    surface.scrollTop = 40
    render(<MarkdownEditOutline hostRef={h.ref} content={SOURCE} editor={null} />)
    finishDebounce()
    const bar = screen.getByTestId('markdown-edit-section')
    expect([...bar.querySelectorAll('button')].map(b => b.textContent)).toEqual(['Guide', 'Usage'])

    // Real rows measured: the content is taller, no scroll event fires.
    scrollHeight = 1000
    const content = surface.firstElementChild!
    act(() => { for (const o of observed) if (o.target === content) o.cb([], {} as ResizeObserver) })
    expect([...bar.querySelectorAll('button')].map(b => b.textContent)).toEqual(['Guide'])
  })

  it('re-reads the top line when a hidden tab is shown again', () => {
    // Frames run when flushed, so each read is its own frame as in a browser.
    const frames: FrameRequestCallback[] = []
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => frames.push(cb))
    vi.stubGlobal('cancelAnimationFrame', () => {})
    const flush = () => act(() => { while (frames.length) frames.shift()!(0) })
    const observed: { target: Element; cb: ResizeObserverCallback }[] = []
    vi.stubGlobal('ResizeObserver', class {
      constructor(private cb: ResizeObserverCallback) {}
      observe(target: Element) { observed.push({ target, cb: this.cb }) }
      disconnect() {}
    })
    const h = editorHost(7)
    const surface = h.ref.current!.querySelector<HTMLElement>('.pierre-surface')!
    render(<MarkdownEditOutline hostRef={h.ref} content={SOURCE} editor={null} />)
    finishDebounce()
    flush()
    const bar = screen.getByTestId('markdown-edit-section')
    act(() => h.scrollTo(110))
    flush()
    expect([...bar.querySelectorAll('button')].map(b => b.textContent)).toEqual(['Guide', 'Usage'])

    // Hidden: no row has a box, so the top line falls back to the first line.
    const rows = [...surface.querySelector('diffs-container')!.shadowRoot!.querySelectorAll<HTMLElement>('[data-line]')]
    const boxes = rows.map(row => row.getBoundingClientRect)
    rows.forEach(row => { row.getBoundingClientRect = () => rect(0, 0) })
    act(() => { for (const o of observed) if (o.target === surface) o.cb([], {} as ResizeObserver) })
    flush()
    expect([...bar.querySelectorAll('button')].map(b => b.textContent)).toEqual(['Guide'])

    // Shown again: the surface regains its size and the bar follows the real top line.
    rows.forEach((row, i) => { row.getBoundingClientRect = boxes[i] })
    act(() => { for (const o of observed) if (o.target === surface) o.cb([], {} as ResizeObserver) })
    flush()
    expect([...bar.querySelectorAll('button')].map(b => b.textContent)).toEqual(['Guide', 'Usage'])
  })

  it('names the last section once the editor is scrolled to the bottom', () => {
    stubFrames()
    const h = editorHost(7)
    const surface = h.ref.current!.querySelector<HTMLElement>('.pierre-surface')!
    Object.defineProperty(surface, 'scrollHeight', { value: 140 })
    Object.defineProperty(surface, 'clientHeight', { value: 100 })
    render(<MarkdownEditOutline hostRef={h.ref} content={SOURCE} editor={null} />)
    finishDebounce()
    const bar = screen.getByTestId('markdown-edit-section')
    surface.scrollTop = 40
    act(() => h.scrollTo(40))
    expect([...bar.querySelectorAll('button')].map(b => b.textContent)).toEqual(['Guide', 'Usage'])
  })

  it('collapses a three-deep path into an ancestor menu that jumps to its heading', () => {
    stubFrames()
    const jumpToLine = vi.fn()
    const { h } = renderParsed(DEEP_SOURCE, { jumpToLine, focus: vi.fn() })
    const bar = screen.getByTestId('markdown-edit-section')

    act(() => h.scrollTo(85))
    const controls = within(bar).getAllByRole('button')
    expect(controls).toHaveLength(2)
    expect(controls.map(control => control.textContent)).toEqual(['', 'Build'])

    fireEvent.keyDown(within(bar).getByRole('button', { name: 'Contents: Guide > Setup' }), { key: 'Enter' })
    expect(screen.getAllByRole('menuitem').map(item => item.textContent)).toEqual(['Guide', 'Setup'])
    fireEvent.click(screen.getByRole('menuitem', { name: 'Setup' }))
    act(() => vi.runOnlyPendingTimers())
    expect(jumpToLine).toHaveBeenLastCalledWith(3, undefined, 'top')
  })

  it('leaves focus in the editor after an ancestor is picked from the menu', () => {
    stubFrames()
    const editorInput = document.createElement('textarea')
    document.body.appendChild(editorInput)
    try {
      const jumpToLine = vi.fn(() => editorInput.focus())
      const { h } = renderParsed(DEEP_SOURCE, { jumpToLine, focus: vi.fn() })
      const bar = screen.getByTestId('markdown-edit-section')
      act(() => h.scrollTo(85))
      fireEvent.keyDown(within(bar).getByRole('button', { name: 'Contents: Guide > Setup' }), { key: 'Enter' })
      fireEvent.click(screen.getByRole('menuitem', { name: 'Guide' }))
      act(() => vi.runOnlyPendingTimers())
      expect(screen.queryByRole('menuitem', { name: 'Guide' })).toBeNull()
      expect(jumpToLine).toHaveBeenLastCalledWith(1, undefined, 'top')
      expect(document.activeElement).toBe(editorInput)
    } finally {
      editorInput.remove()
    }
  })

  it('keeps file-authored heading controls out of guide targets', () => {
    stubFrames()
    const { h } = renderParsed(DEEP_SOURCE)
    const bar = screen.getByTestId('markdown-edit-section')
    expect(bar.hasAttribute('data-guide-untrusted')).toBe(true)
    expect(screen.getByTestId('markdown-edit-rail-box').hasAttribute('data-guide-untrusted')).toBe(true)
    act(() => h.scrollTo(85))
    fireEvent.keyDown(within(bar).getByRole('button', { name: 'Contents: Guide > Setup' }), { key: 'Enter' })
    const item = screen.getByRole('menuitem', { name: 'Guide' })
    expect(item.closest('[data-guide-untrusted]')).not.toBeNull()
    item.focus()
    fireEvent.keyDown(item, { key: 'Escape' })
    act(() => vi.runOnlyPendingTimers())
    expect(screen.queryByRole('menuitem', { name: 'Guide' })).toBeNull()
  })

  it('lets Escape dismiss the ancestor menu without reaching the panel key handler', () => {
    stubFrames()
    const { h } = renderParsed(DEEP_SOURCE)
    const bar = screen.getByTestId('markdown-edit-section')
    act(() => h.scrollTo(85))
    const trigger = within(bar).getByRole('button', { name: 'Contents: Guide > Setup' })
    fireEvent.keyDown(trigger, { key: 'Enter' })
    const item = screen.getByRole('menuitem', { name: 'Guide' })
    const panelEscape = vi.fn()
    document.addEventListener('keydown', panelEscape)
    try {
      item.focus()
      fireEvent.keyDown(item, { key: 'Escape' })
      act(() => vi.runOnlyPendingTimers())
      expect(screen.queryByRole('menuitem', { name: 'Guide' })).toBeNull()
      expect(panelEscape).not.toHaveBeenCalled()
      expect(document.activeElement).toBe(trigger)
    } finally {
      document.removeEventListener('keydown', panelEscape)
    }
  })

  it('jumps with the heading line at the top of the editor', () => {
    stubFrames()
    const jumpToLine = vi.fn()
    renderParsed(SOURCE, { jumpToLine, focus: vi.fn() })
    const bar = screen.getByTestId('markdown-edit-section')
    fireEvent.click(within(bar).getByRole('button', { name: 'Guide' }))
    expect(jumpToLine).toHaveBeenLastCalledWith(1, undefined, 'top')
    const rail = screen.getByRole('navigation', { name: 'Table of contents' })
    fireEvent.click(within(rail).getByRole('button', { name: 'Usage' }))
    expect(jumpToLine).toHaveBeenLastCalledWith(6, undefined, 'top')
  })

  it('does not jump with stale line numbers while a new parse is pending', () => {
    stubFrames()
    const jumpToLine = vi.fn()
    const { h, view } = renderParsed(SOURCE, { jumpToLine, focus: vi.fn() })
    autoRespond = false

    const updated = ['intro', '# Updated', 'text', '## Details'].join('\n')
    view.rerender(<MarkdownEditOutline hostRef={h.ref} content={updated} editor={{ jumpToLine, focus: vi.fn() }} />)

    const staleBar = screen.getByTestId('markdown-edit-section')
    fireEvent.click(within(staleBar).getByRole('button', { name: 'Guide' }))
    const staleRail = screen.getByRole('navigation', { name: 'Table of contents' })
    fireEvent.click(within(staleRail).getByRole('button', { name: 'Usage' }))
    expect(jumpToLine).not.toHaveBeenCalled()

    finishDebounce()
    act(() => workers.at(-1)!.respond())
    const freshRail = screen.getByRole('navigation', { name: 'Table of contents' })
    fireEvent.click(within(freshRail).getByRole('button', { name: 'Updated' }))
    expect(jumpToLine).toHaveBeenLastCalledWith(2, undefined, 'top')
  })

  it('debounces edits and ignores an answer superseded before the next debounce', () => {
    stubFrames()
    const { h, view } = renderParsed()
    const bar = screen.getByTestId('markdown-edit-section')
    autoRespond = false

    view.rerender(<MarkdownEditOutline hostRef={h.ref} content={'# Intermediate\na'} editor={null} />)
    finishDebounce()
    const staleWorker = workers.at(-1)!
    const staleRequest = staleWorker.requests.at(-1)!

    const latest = '# Latest\na\n## Final'
    view.rerender(<MarkdownEditOutline hostRef={h.ref} content={latest} editor={null} />)
    expect(staleWorker.terminated).toBe(true)
    act(() => staleWorker.respond(staleRequest))
    expect([...bar.querySelectorAll('button')].map(button => button.textContent)).toEqual(['Guide'])

    finishDebounce()
    const freshWorker = workers.at(-1)!
    expect(freshWorker).not.toBe(staleWorker)
    expect(freshWorker.requests[0]).toBe(latest)
    act(() => freshWorker.respond())
    expect([...bar.querySelectorAll('button')].map(button => button.textContent)).toEqual(['Latest'])
  })

  it('waits for a slow answer up to the deadline', () => {
    autoRespond = false
    stubFrames()
    const h = editorHost(1)
    render(<MarkdownEditOutline hostRef={h.ref} content={'# Cold'} editor={null} />)
    finishDebounce()
    const worker = workers[0]
    expect(worker.requests).toEqual(['# Cold'])

    act(() => vi.advanceTimersByTime(EDIT_OUTLINE_TIMEOUT_MS - 1))
    expect(worker.terminated).toBe(false)
    act(() => worker.respond())
    expect(screen.getByRole('button', { name: 'Cold' })).not.toBeNull()
    expect(worker.terminated).toBe(true)
  })

  it('never parses the first render on the main thread and kills a worker past the deadline', () => {
    autoRespond = false
    stubFrames()
    const pathological = `# ${'*'.repeat(10_000)}`
    const h = editorHost(1)
    const { container } = render(<MarkdownEditOutline hostRef={h.ref} content={pathological} editor={null} />)
    expect(container.innerHTML).toBe('')

    finishDebounce()
    expect(workers[0].requests[0]).toBe(pathological)
    expect(container.innerHTML).toBe('')
    act(() => vi.advanceTimersByTime(EDIT_OUTLINE_TIMEOUT_MS))
    expect(workers[0].terminated).toBe(true)
    expect(screen.queryByTestId('markdown-edit-section')).toBeNull()
  })

  for (const failure of ['error', 'messageerror'] as const) {
    it(`hides the outline quietly on worker ${failure} and retries after a later edit`, () => {
      stubFrames()
      const { h, view } = renderParsed()
      expect(screen.getByTestId('markdown-edit-section')).not.toBeNull()
      autoRespond = false
      view.rerender(<MarkdownEditOutline hostRef={h.ref} content={'# Broken'} editor={null} />)
      finishDebounce()
      const failedWorker = workers.at(-1)!
      act(() => {
        if (failure === 'error') failedWorker.emitError()
        else failedWorker.emitMessageError()
      })
      expect(screen.queryByTestId('markdown-edit-section')).toBeNull()
      expect(screen.queryByTestId('markdown-edit-section')).toBeNull()
      expect(failedWorker.terminated).toBe(true)

      autoRespond = true
      view.rerender(<MarkdownEditOutline hostRef={h.ref} content={'# Recovered'} editor={null} />)
      finishDebounce()
      expect(screen.getByRole('button', { name: 'Recovered' })).not.toBeNull()
      expect(workers.at(-1)).not.toBe(failedWorker)
    })
  }

  it('renders nothing when the worker reports no headings', () => {
    autoRespond = false
    stubFrames()
    const h = editorHost(1)
    const { container } = render(<MarkdownEditOutline hostRef={h.ref} content={'# Broken'} editor={null} />)
    finishDebounce()
    const request = workers[0].requests[0]
    act(() => workers[0].respond(request, []))
    expect(workers[0].terminated).toBe(true)
    expect(container.innerHTML).toBe('')
  })

  it('hides the outline quietly when worker construction or postMessage throws', () => {
    stubFrames()
    constructorError = new Error('blocked')
    const h = editorHost(1)
    const first = render(<MarkdownEditOutline hostRef={h.ref} content={'# A'} editor={null} />)
    finishDebounce()
    expect(screen.queryByTestId('markdown-edit-section')).toBeNull()
    first.unmount()

    constructorError = null
    autoRespond = false
    const second = render(<MarkdownEditOutline hostRef={h.ref} content={'# B'} editor={null} />)
    finishDebounce()
    act(() => workers[0].respond())
    postMessageError = new Error('clone failed')
    second.rerender(<MarkdownEditOutline hostRef={h.ref} content={'# C'} editor={null} />)
    finishDebounce()
    expect(workers.at(-1)?.terminated).toBe(true)
    expect(screen.queryByTestId('markdown-edit-section')).toBeNull()
  })

  it('shows no outline when Worker is unavailable', () => {
    vi.stubGlobal('Worker', undefined)
    stubFrames()
    const h = editorHost(1)
    const { container } = render(<MarkdownEditOutline hostRef={h.ref} content={'# A'} editor={null} />)
    finishDebounce()
    expect(container.innerHTML).toBe('')
    expect(workers).toHaveLength(0)
  })

  it('keeps the section bar but drops the rail past RAIL_MAX_HEADINGS headings', () => {
    stubFrames()
    const many = Array.from({ length: RAIL_MAX_HEADINGS + 1 }, (_, i) => `## H${i}`).join('\n')
    renderParsed(many)
    expect(screen.getByTestId('markdown-edit-section')).not.toBeNull()
    expect(screen.queryByRole('navigation', { name: 'Table of contents' })).toBeNull()
  })

  it('keeps the rail but not the section bar on a file that fits the view', () => {
    stubFrames()
    const h = editorHost(7, { scrollHeight: 100 })
    render(<MarkdownEditOutline hostRef={h.ref} content={SOURCE} editor={null} />)
    finishDebounce()
    expect(screen.queryByTestId('markdown-edit-section')).toBeNull()
    expect(screen.getByRole('navigation', { name: 'Table of contents' })).not.toBeNull()
  })

  it('shows the section bar when wrapped content grows without a surface resize', () => {
    const frames: FrameRequestCallback[] = []
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frames.push(cb); return frames.length })
    vi.stubGlobal('cancelAnimationFrame', () => {})
    const flush = () => act(() => { while (frames.length) frames.shift()!(0) })
    const observed: { target: Element; cb: ResizeObserverCallback }[] = []
    vi.stubGlobal('ResizeObserver', class {
      constructor(private cb: ResizeObserverCallback) {}
      observe(target: Element) { observed.push({ target, cb: this.cb }) }
      disconnect() {}
    })
    const h = editorHost(7, { scrollHeight: 100 })
    const surface = h.ref.current!.querySelector<HTMLElement>('.pierre-surface')!
    let scrollHeight = 100
    Object.defineProperty(surface, 'scrollHeight', { get: () => scrollHeight, configurable: true })
    render(<MarkdownEditOutline hostRef={h.ref} content={SOURCE} editor={null} />)
    finishDebounce()
    flush()
    expect(screen.queryByTestId('markdown-edit-section')).toBeNull()

    scrollHeight = 240
    const scrollContent = surface.firstElementChild!
    act(() => { for (const o of observed) if (o.target === scrollContent) o.cb([], {} as ResizeObserver) })
    flush()
    expect(screen.getByTestId('markdown-edit-section')).not.toBeNull()
  })

  it('keeps the bar after a resize while the first parse is pending', () => {
    autoRespond = false
    stubFrames()
    const observed: { target: Element; cb: ResizeObserverCallback }[] = []
    vi.stubGlobal('ResizeObserver', class {
      constructor(private cb: ResizeObserverCallback) {}
      observe(target: Element) { observed.push({ target, cb: this.cb }) }
      disconnect() {}
    })
    const h = editorHost(7, { scrollHeight: 120 })
    const surface = h.ref.current!.querySelector<HTMLElement>('.pierre-surface')!
    render(<MarkdownEditOutline hostRef={h.ref} content={SOURCE} editor={null} />)

    // No section bar exists until the worker answers, so the resize must use
    // the full current editor height rather than subtracting an assumed row.
    act(() => { for (const o of observed) if (o.target === surface) o.cb([], {} as ResizeObserver) })
    finishDebounce()
    act(() => workers[0].respond())

    expect(screen.getByTestId('markdown-edit-section')).not.toBeNull()
  })

  it('drops the bar when the file fits in the editor height available without it', () => {
    const frames: FrameRequestCallback[] = []
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frames.push(cb); return frames.length })
    vi.stubGlobal('cancelAnimationFrame', () => {})
    const flush = () => act(() => { while (frames.length) frames.shift()!(0) })
    const observed: { target: Element; cb: ResizeObserverCallback }[] = []
    vi.stubGlobal('ResizeObserver', class {
      constructor(private cb: ResizeObserverCallback) {}
      observe(target: Element) { observed.push({ target, cb: this.cb }) }
      disconnect() {}
    })
    const h = editorHost(7)
    const surface = h.ref.current!.querySelector<HTMLElement>('.pierre-surface')!
    let scrollHeight = 1000
    Object.defineProperty(surface, 'scrollHeight', { get: () => scrollHeight, configurable: true })
    Object.defineProperty(surface, 'clientHeight', {
      get: () => document.querySelector('[data-testid="markdown-edit-section"]') ? 172 : 200,
      configurable: true,
    })
    render(<MarkdownEditOutline hostRef={h.ref} content={SOURCE} editor={null} />)
    finishDebounce()
    flush()
    const bar = screen.getByTestId('markdown-edit-section')
    bar.getBoundingClientRect = () => rect(0, 28)

    // The bar leaves 172 px for the editor. Without its 28 px row, all 200 px
    // of content fit, so the result must match opening at this size bar-free.
    scrollHeight = 200
    act(() => { for (const o of observed) if (o.target === surface) o.cb([], {} as ResizeObserver) })
    flush()
    expect(screen.queryByTestId('markdown-edit-section')).toBeNull()
  })

  it('puts the bar in the slot before the editor and starts the rail at the editor top', () => {
    stubFrames()
    const h = editorHost(7)
    const slot = document.createElement('div')
    h.ref.current.before(slot)
    Object.defineProperty(h.ref.current, 'offsetTop', { value: 64, configurable: true })
    render(<MarkdownEditOutline hostRef={h.ref} content={SOURCE} editor={null} barSlot={slot} />)
    finishDebounce()
    const bar = screen.getByTestId('markdown-edit-section')
    // In the slot, so it precedes the editor in the focus order too.
    expect(slot.contains(bar)).toBe(true)
    expect(bar.compareDocumentPosition(h.ref.current) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // The rail spans the editor alone, below whatever sits above it.
    const box = screen.getByTestId('markdown-edit-rail-box')
    expect(box.style.top).toBe('64px')
    expect(box.contains(screen.getByRole('navigation', { name: 'Table of contents' }))).toBe(true)
  })

  it('renders nothing for a file with no headings', () => {
    stubFrames()
    const h = editorHost(2)
    const { container } = render(<MarkdownEditOutline hostRef={h.ref} content={'just text\nmore'} editor={null} />)
    finishDebounce()
    expect(container.innerHTML).toBe('')
  })

  it('renders nothing while the editor has no Pierre surface', () => {
    const host = document.createElement('div')
    host.append(document.createElement('textarea'))
    document.body.append(host)
    const { container } = render(<MarkdownEditOutline hostRef={{ current: host }} content={SOURCE} editor={null} />)
    finishDebounce()
    expect(container.innerHTML).toBe('')
  })
})

describe('MarkdownPanelOutline', () => {
  it('shows the source outline only in a plain Edit view', () => {
    stubFrames()
    const h = editorHost(7)
    const props = { isMarkdown: true, containerRef: h.ref, content: SOURCE, editor: null }
    const edit = render(<MarkdownPanelOutline {...props} editing diffMode={false} />)
    finishDebounce()
    expect(edit.getByTestId('markdown-edit-section')).not.toBeNull()
    edit.unmount()
    // Past the debounce, so a parse that did run would have drawn the outline.
    const diff = render(<MarkdownPanelOutline {...props} editing diffMode />)
    finishDebounce()
    expect(diff.queryByTestId('markdown-edit-section')).toBeNull()
    expect(diff.queryByRole('navigation', { name: 'Table of contents' })).toBeNull()
    diff.unmount()
    const notMd = render(<MarkdownPanelOutline {...props} isMarkdown={false} editing diffMode={false} />)
    finishDebounce()
    expect(notMd.container.innerHTML).toBe('')
  })
})

describe('firstVisibleLine', () => {
  it('reads the first row below the surface top edge', () => {
    const surface = document.createElement('div')
    surface.getBoundingClientRect = () => rect(100, 200)
    const host = document.createElement('diffs-container')
    const shadow = host.attachShadow({ mode: 'open' })
    for (const [line, top] of [[10, 60], [11, 95], [12, 120]] as const) {
      const row = document.createElement('div')
      row.setAttribute('data-line', String(line))
      row.getBoundingClientRect = () => rect(top, 20)
      shadow.append(row)
    }
    surface.append(host)
    document.body.append(surface)
    expect(firstVisibleLine(surface)).toBe(11)
  })

  it('skips a row that shows only a sliver under the top edge', () => {
    const surface = document.createElement('div')
    surface.getBoundingClientRect = () => rect(93, 200)
    const host = document.createElement('diffs-container')
    const shadow = host.attachShadow({ mode: 'open' })
    for (const [line, top] of [[116, 75], [117, 95]] as const) {
      const row = document.createElement('div')
      row.setAttribute('data-line', String(line))
      row.getBoundingClientRect = () => rect(top, 20)
      shadow.append(row)
    }
    surface.append(host)
    document.body.append(surface)
    expect(firstVisibleLine(surface)).toBe(117)
  })

  it('keeps a tall wrapped row past its middle while a real part of it shows', () => {
    const surface = document.createElement('div')
    surface.getBoundingClientRect = () => rect(100, 200)
    const host = document.createElement('diffs-container')
    const shadow = host.attachShadow({ mode: 'open' })
    // Line 40 wraps to 400 px; 150 px of it shows, under its middle. Line 41 is
    // built past the bottom edge (overscan) and must not count.
    for (const [line, top, height] of [[40, -150, 400], [41, 320, 20]] as const) {
      const row = document.createElement('div')
      row.setAttribute('data-line', String(line))
      row.getBoundingClientRect = () => rect(top, height)
      shadow.append(row)
    }
    surface.append(host)
    document.body.append(surface)
    expect(firstVisibleLine(surface)).toBe(40)
  })
})
