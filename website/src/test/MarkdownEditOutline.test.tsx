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
import { minHeadingLevel } from '../components/MarkdownToc'
import { firstVisibleLine } from '../pierre/pierreRows'

const EDIT_OUTLINE_PARSE_DELAY_MS = 180
const EDIT_OUTLINE_PARSE_TIMEOUT_MS = 2_000
const EDIT_OUTLINE_LOAD_TIMEOUT_MS = 15_000
const workers: FakeWorker[] = []
let autoReady = true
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

  ready() {
    if (this.terminated) return
    this.onmessage?.({ data: false } as MessageEvent<SourceHeadingsWorkerResponse>)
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
  autoReady = true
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

/** A scroll box holding a Pierre-shaped surface at y=0 with one 20 px row per line. */
function editorHost(lines: number) {
  const host = document.createElement('div')
  const surface = document.createElement('div')
  surface.className = 'pierre-surface'
  surface.getBoundingClientRect = () => rect(0, 100)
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
  act(() => {
    vi.advanceTimersByTime(EDIT_OUTLINE_PARSE_DELAY_MS)
    if (autoReady) workers.at(-1)?.ready()
  })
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
    expect(jumpToLine).toHaveBeenLastCalledWith(3, undefined, 'top')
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

  it('waits through a slow cold load, then starts the bounded parse timer at ready', () => {
    autoReady = false
    stubFrames()
    const h = editorHost(1)
    render(<MarkdownEditOutline hostRef={h.ref} content={'# Cold'} editor={null} />)
    finishDebounce()
    const worker = workers[0]
    expect(worker.requests).toHaveLength(0)

    act(() => vi.advanceTimersByTime(EDIT_OUTLINE_LOAD_TIMEOUT_MS - 1))
    expect(worker.terminated).toBe(false)
    act(() => worker.ready())
    expect(screen.getByRole('button', { name: 'Cold' })).not.toBeNull()
    expect(worker.terminated).toBe(true)
  })

  it('kills a worker that never finishes loading within the load deadline', () => {
    autoReady = false
    stubFrames()
    const h = editorHost(1)
    render(<MarkdownEditOutline hostRef={h.ref} content={'# Hung'} editor={null} />)
    finishDebounce()
    act(() => vi.advanceTimersByTime(EDIT_OUTLINE_LOAD_TIMEOUT_MS))
    expect(workers[0].terminated).toBe(true)
    expect(workers[0].requests).toHaveLength(0)
    expect(screen.getByTestId('markdown-edit-outline-error')).toHaveTextContent('Section outline unavailable')
  })

  it('never parses the first render on the main thread and kills an over-time parse', () => {
    autoRespond = false
    stubFrames()
    const pathological = `# ${'*'.repeat(10_000)}`
    const h = editorHost(1)
    const { container } = render(<MarkdownEditOutline hostRef={h.ref} content={pathological} editor={null} />)
    expect(container.innerHTML).toBe('')

    finishDebounce()
    expect(workers[0].requests[0]).toBe(pathological)
    expect(container.innerHTML).toBe('')
    act(() => vi.advanceTimersByTime(EDIT_OUTLINE_PARSE_TIMEOUT_MS))
    expect(workers[0].terminated).toBe(true)
    expect(screen.getByTestId('markdown-edit-outline-error')).toHaveTextContent('Section outline unavailable')
  })

  for (const failure of ['error', 'messageerror'] as const) {
    it(`fails closed on worker ${failure} and retries only after a later edit`, () => {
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
      expect(screen.getByTestId('markdown-edit-outline-error')).toHaveTextContent('Section outline unavailable')
      expect(failedWorker.terminated).toBe(true)

      autoRespond = true
      view.rerender(<MarkdownEditOutline hostRef={h.ref} content={'# Recovered'} editor={null} />)
      finishDebounce()
      expect(screen.getByRole('button', { name: 'Recovered' })).not.toBeNull()
      expect(screen.queryByTestId('markdown-edit-outline-error')).toBeNull()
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

  it('fails closed when worker construction or postMessage throws', () => {
    stubFrames()
    constructorError = new Error('blocked')
    const h = editorHost(1)
    const first = render(<MarkdownEditOutline hostRef={h.ref} content={'# A'} editor={null} />)
    finishDebounce()
    expect(screen.getByTestId('markdown-edit-outline-error')).toHaveTextContent('Section outline unavailable')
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
    expect(screen.getByTestId('markdown-edit-outline-error')).toHaveTextContent('Section outline unavailable')
  })

  it('shows no outline when Worker is unavailable', () => {
    vi.stubGlobal('Worker', undefined)
    stubFrames()
    const h = editorHost(1)
    const { container } = render(<MarkdownEditOutline hostRef={h.ref} content={'# A'} editor={null} />)
    finishDebounce()
    expect(container.innerHTML).toBe('')
    expect(screen.queryByTestId('markdown-edit-outline-error')).toBeNull()
    expect(workers).toHaveLength(0)
  })

  it('finds the shallowest level of 150,000 headings without a RangeError', () => {
    const entries = Array.from({ length: 150_000 }, (_, index) => ({ level: (index % 5) + 2, text: 'h', index }))
    entries[149_999] = { level: 1, text: 'h', index: 149_999 }
    expect(minHeadingLevel(entries)).toBe(1)
  })

  it('keeps the section bar but drops the rail past RAIL_MAX_HEADINGS headings', () => {
    stubFrames()
    const many = Array.from({ length: RAIL_MAX_HEADINGS + 1 }, (_, i) => `## H${i}`).join('\n')
    renderParsed(many)
    expect(screen.getByTestId('markdown-edit-section')).not.toBeNull()
    expect(screen.queryByRole('navigation', { name: 'Table of contents' })).toBeNull()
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
    const diff = render(<MarkdownPanelOutline {...props} editing diffMode />)
    expect(diff.queryByTestId('markdown-edit-section')).toBeNull()
    diff.unmount()
    const notMd = render(<MarkdownPanelOutline {...props} isMarkdown={false} editing diffMode={false} />)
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
})
