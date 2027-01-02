/**
 * `useMarkdownPanelEditAtLine`: Preview -> Edit hands the editor the source line
 * at the top of the preview, aligned to the top, once the editor handle arrives;
 * Edit -> Preview scrolls the preview to the editor's top line once it renders.
 * Layout is stubbed per element: happy-dom has no layout engine.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import type { RefObject } from 'react'
import { useMarkdownPanelEditAtLine } from '../components/useMarkdownPanelEditAtLine'

afterEach(() => { document.body.replaceChildren(); vi.unstubAllGlobals() })

function box(el: Element, top: number, height: number) {
  el.getBoundingClientRect = () => ({ top, bottom: top + height, height, width: 100, left: 0, right: 100, x: 0, y: top, toJSON: () => ({}) }) as DOMRect
}

/** A side-panel preview scrolled so the block starting at `line` crosses the top edge. */
function preview(line: number) {
  const viewport = document.createElement('div')
  const root = document.createElement('div')
  const group = document.createElement('div')
  group.setAttribute('data-block-start', '1')
  const p = document.createElement('p')
  p.setAttribute('data-sourcepos', `${line}:1-${line + 2}:10`)
  group.append(p)
  root.append(group)
  viewport.append(root)
  document.body.append(viewport)
  box(viewport, 100, 600)
  box(p, 80, 60)
  const ref = <T extends HTMLElement>(el: T | null) => ({ current: el }) as RefObject<T>
  return { previewRef: ref(root), sidePanelScrollRef: ref(viewport), fullscreenPreviewRef: ref<HTMLDivElement>(null), fullscreenBodyRef: ref<HTMLDivElement>(null) }
}

function mount(line: number) {
  const refs = preview(line)
  const setEditing = vi.fn()
  const guardDraft = async (proceed: () => void) => { proceed() }
  const jumpToLine = vi.fn()
  const editor = { jumpToLine, focus: vi.fn() }
  const hook = renderHook(({ editing, revealEditor }) => useMarkdownPanelEditAtLine({
    editing, setEditing, guardDraft, isMarkdown: true, diffMode: false, fullscreen: false, revealEditor, ...refs,
  }), { initialProps: { editing: false, revealEditor: null as typeof editor | null } })
  return { ...hook, setEditing, jumpToLine, editor }
}

describe('useMarkdownPanelEditAtLine', () => {
  it('opens the editor at the preview’s top line, aligned to the top, once the handle arrives', async () => {
    const m = mount(42)
    await act(async () => { m.result.current() })
    expect(m.setEditing).toHaveBeenCalledWith(true)
    m.rerender({ editing: true, revealEditor: null })
    expect(m.jumpToLine).not.toHaveBeenCalled()
    m.rerender({ editing: true, revealEditor: m.editor })
    expect(m.jumpToLine).toHaveBeenCalledExactlyOnceWith(42, undefined, 'top')
  })

  it('leaves the editor at the top when the preview was at line 1', async () => {
    const m = mount(1)
    await act(async () => { m.result.current() })
    m.rerender({ editing: true, revealEditor: m.editor })
    expect(m.jumpToLine).not.toHaveBeenCalled()
  })

  it('drops a line whose editor never attached before the user went back to Preview', async () => {
    const m = mount(42)
    await act(async () => { m.result.current() })
    m.rerender({ editing: true, revealEditor: null })
    await act(async () => { m.result.current() })
    m.rerender({ editing: false, revealEditor: null })
    m.rerender({ editing: true, revealEditor: m.editor })
    expect(m.jumpToLine).not.toHaveBeenCalled()
  })

  it('reads no line when switching back from Edit to Preview', async () => {
    const m = mount(42)
    m.rerender({ editing: true, revealEditor: m.editor })
    await act(async () => { m.result.current() })
    expect(m.setEditing).toHaveBeenCalledWith(false)
    expect(m.jumpToLine).not.toHaveBeenCalled()
  })
})

/** Animation frames run only when the test flushes them; a cancelled one never runs. */
function manualFrames() {
  const queue = new Map<number, FrameRequestCallback>()
  let next = 0
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { queue.set(++next, cb); return next })
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { queue.delete(id) })
  return {
    flush: () => act(() => { const due = [...queue.values()]; queue.clear(); for (const cb of due) cb(0) }),
    pending: () => queue.size,
  }
}

/**
 * A panel in Edit, its editor scrolled so `line` is the top row, that the test
 * switches to Preview: the editor surface leaves the scroll box, the preview root
 * arrives empty, and `render` adds the preview block for `line` 600px down.
 */
function editing(line: number, { isMarkdown = true, diffMode = false, fullscreen = false } = {}) {
  const frames = manualFrames()
  const viewport = document.createElement('div')
  let scrollTop = 0
  Object.defineProperty(viewport, 'scrollTop', { get: () => scrollTop, set: (v: number) => { scrollTop = v } })
  box(viewport, 100, 600)
  const surface = document.createElement('div')
  surface.className = 'pierre-surface'
  const host = document.createElement('diffs-container')
  const shadow = host.attachShadow({ mode: 'open' })
  for (const [n, top] of [[line - 1, 80], [line, 100], [line + 1, 120]]) {
    const row = document.createElement('div')
    row.setAttribute('data-line', String(n))
    shadow.append(row)
    box(row, top, 20)
  }
  surface.append(host)
  viewport.append(surface)
  document.body.append(viewport)
  box(surface, 100, 600)
  const root = { current: null } as { current: HTMLDivElement | null }
  const none = { current: null } as RefObject<HTMLDivElement>
  const scroll = { current: viewport } as RefObject<HTMLDivElement>
  const refs = fullscreen
    ? { previewRef: none, sidePanelScrollRef: none, fullscreenPreviewRef: root as RefObject<HTMLDivElement>, fullscreenBodyRef: scroll }
    : { previewRef: root as RefObject<HTMLDivElement>, sidePanelScrollRef: scroll, fullscreenPreviewRef: none, fullscreenBodyRef: none }
  const setEditing = vi.fn()
  const guardDraft = async (proceed: () => void) => { proceed() }
  const hook = renderHook(({ editing }) => useMarkdownPanelEditAtLine({
    editing, setEditing, guardDraft, isMarkdown, diffMode, fullscreen, revealEditor: null, ...refs,
  }), { initialProps: { editing: true } })
  const toPreview = () => {
    surface.remove()
    const el = document.createElement('div')
    viewport.append(el)
    root.current = el
    hook.rerender({ editing: false })
  }
  const render = (at = line) => {
    const g = document.createElement('div')
    g.setAttribute('data-block-start', '1')
    const p = document.createElement('p')
    p.setAttribute('data-sourcepos', `${at}:1-${at + 1}:5`)
    g.append(p)
    root.current!.append(g)
    box(p, 700, 40)
  }
  return { ...hook, ...frames, setEditing, toPreview, render, scrollTop: () => scrollTop }
}

describe('useMarkdownPanelEditAtLine, Edit -> Preview', () => {
  it('scrolls the preview to the editor’s top line once its block renders', async () => {
    const m = editing(42)
    await act(async () => { m.result.current() })
    expect(m.setEditing).toHaveBeenCalledWith(false)
    m.toPreview()
    m.flush()
    expect(m.scrollTop()).toBe(0)
    m.render()
    m.flush()
    expect(m.scrollTop()).toBe(600)
    expect(m.pending()).toBe(0)
  })

  it('scrolls the full-screen body in full screen', async () => {
    const m = editing(42, { fullscreen: true })
    await act(async () => { m.result.current() })
    m.toPreview()
    m.render()
    m.flush()
    expect(m.scrollTop()).toBe(600)
  })

  it('leaves the preview at the top when the editor was at line 1', async () => {
    const m = editing(1)
    await act(async () => { m.result.current() })
    m.toPreview()
    m.render()
    m.flush()
    expect(m.scrollTop()).toBe(0)
    expect(m.pending()).toBe(0)
  })

  it.each([
    ['in diff mode', { diffMode: true }],
    ['for a file that is not markdown', { isMarkdown: false }],
  ])('does nothing %s', async (_label, opts) => {
    const m = editing(42, opts)
    await act(async () => { m.result.current() })
    m.toPreview()
    m.render()
    m.flush()
    expect(m.scrollTop()).toBe(0)
    expect(m.pending()).toBe(0)
  })

  it('drops a line whose block had not rendered before the user went back to Edit', async () => {
    const m = editing(42)
    await act(async () => { m.result.current() })
    m.toPreview()
    m.flush()
    await act(async () => { m.result.current() })
    expect(m.setEditing).toHaveBeenLastCalledWith(true)
    m.rerender({ editing: true })
    m.rerender({ editing: false })
    m.render()
    m.flush()
    expect(m.scrollTop()).toBe(0)
  })

  it('gives up once its frame budget is spent', async () => {
    const m = editing(42)
    await act(async () => { m.result.current() })
    m.toPreview()
    for (let i = 0; i < 100 && m.pending() > 0; i++) m.flush()
    expect(m.pending()).toBe(0)
    m.render()
    m.flush()
    expect(m.scrollTop()).toBe(0)
  })
})
