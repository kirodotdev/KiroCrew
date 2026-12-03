/**
 * The markdown Edit view's section navigation: the bar names the heading path of
 * the editor's top line, follows scroll, and jumps with the heading's line at the
 * top of the editor; the rail renders beside it. The editor is a hand-built
 * Pierre surface (rows in a `diffs-container` shadow root, keyed by `data-line`),
 * with layout stubbed because happy-dom has none.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent, act, within } from '@testing-library/react'
import type { RefObject } from 'react'
import MarkdownEditOutline, { MarkdownPanelOutline } from '../components/MarkdownEditOutline'
import { firstVisibleLine } from '../pierre/pierreRows'

afterEach(() => {
  vi.unstubAllGlobals()
  document.body.replaceChildren()
})

const SOURCE = ['# Guide', 'a', '## Setup', 'b', 'c', '## Usage', 'd'].join('\n')

function rect(top: number, height: number): DOMRect {
  return { top, bottom: top + height, height, width: 100, left: 0, right: 100, x: 0, y: top, toJSON: () => ({}) } as DOMRect
}

/** A scroll box holding a Pierre-shaped surface at y=0 with one 20 px row per line; `scrollTo` moves the rows up. */
function editorHost(lines: number) {
  const host = document.createElement('div')
  const surface = document.createElement('div')
  surface.className = 'pierre-surface'
  surface.getBoundingClientRect = () => rect(0, 100)
  // Pierre is not imported here, so `diffs-container` is a plain element and the
  // test opens its shadow root; the helpers only read that root's rows.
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

describe('MarkdownEditOutline', () => {
  it('names the heading path of the top line and follows scroll', async () => {
    stubFrames()
    const h = editorHost(7)
    render(<MarkdownEditOutline hostRef={h.ref} content={SOURCE} editor={null} />)
    const bar = await screen.findByTestId('markdown-edit-section')
    expect([...bar.querySelectorAll('button')].map(b => b.textContent)).toEqual(['Guide'])
    act(() => h.scrollTo(85)) // row 5 (top 80..100) is first below the edge
    expect([...bar.querySelectorAll('button')].map(b => b.textContent)).toEqual(['Guide', 'Setup'])
  })

  it('names the last section once the editor is scrolled to the bottom', async () => {
    stubFrames()
    const h = editorHost(7)
    const surface = h.ref.current!.querySelector<HTMLElement>('.pierre-surface')!
    Object.defineProperty(surface, 'scrollHeight', { value: 140 })
    Object.defineProperty(surface, 'clientHeight', { value: 100 })
    render(<MarkdownEditOutline hostRef={h.ref} content={SOURCE} editor={null} />)
    const bar = await screen.findByTestId('markdown-edit-section')
    // Row 3 is at the top, inside "Setup"; but the view cannot scroll further, so
    // the final "Usage" section (line 6) is the one the reader has reached.
    surface.scrollTop = 40
    act(() => h.scrollTo(40))
    expect([...bar.querySelectorAll('button')].map(b => b.textContent)).toEqual(['Guide', 'Usage'])
  })

  it('jumps with the heading line at the top of the editor', async () => {
    stubFrames()
    const h = editorHost(7)
    const jumpToLine = vi.fn()
    render(<MarkdownEditOutline hostRef={h.ref} content={SOURCE} editor={{ jumpToLine, focus: vi.fn() }} />)
    const bar = await screen.findByTestId('markdown-edit-section')
    fireEvent.click(within(bar).getByRole('button', { name: 'Guide' }))
    expect(jumpToLine).toHaveBeenLastCalledWith(1, undefined, 'top')
    // The rail's ticks jump the same way.
    const rail = screen.getByRole('navigation', { name: 'Table of contents' })
    fireEvent.click(within(rail).getByRole('button', { name: 'Usage' }))
    expect(jumpToLine).toHaveBeenLastCalledWith(6, undefined, 'top')
  })

  it('renders nothing for a file with no headings', () => {
    const h = editorHost(2)
    const { container } = render(<MarkdownEditOutline hostRef={h.ref} content={'just text\nmore'} editor={null} />)
    expect(container.innerHTML).toBe('')
  })
})

describe('MarkdownPanelOutline', () => {
  it('shows the source outline only in a plain Edit view', () => {
    const h = editorHost(7)
    const props = { isMarkdown: true, containerRef: h.ref, content: SOURCE, editor: null }
    const edit = render(<MarkdownPanelOutline {...props} editing diffMode={false} />)
    expect(edit.queryByTestId('markdown-edit-section')).not.toBeNull()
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
