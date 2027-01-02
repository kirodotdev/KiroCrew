/**
 * The Edit/Preview toggle keeps how far into the top block the reader was, as a
 * share of the block's rendered height: `topVisibleSourceBlock` reads it from the
 * preview, `codeRowSpans` measures the editor's rows, and
 * `useMarkdownPanelEditAtLine` applies it in each direction. Layout is stubbed per
 * element: happy-dom has no layout engine.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import type { RefObject } from 'react'
import { clampBlockFraction, topVisibleSourceBlock } from '../components/markdownPanelSourcePos'
import { codeRowSpans } from '../utils/pierreShadow'
import { useMarkdownPanelEditAtLine } from '../components/useMarkdownPanelEditAtLine'

afterEach(() => { document.body.replaceChildren(); vi.unstubAllGlobals() })

function box(el: Element, top: number, height: number) {
  el.getBoundingClientRect = () => ({ top, bottom: top + height, height, width: 100, left: 0, right: 100, x: 0, y: top, toJSON: () => ({}) }) as DOMRect
}

/** A box whose `scrollTop` the test can read and that moves nothing. */
function scrollable(el: HTMLElement) {
  let scrollTop = 0
  Object.defineProperty(el, 'scrollTop', { get: () => scrollTop, set: (v: number) => { scrollTop = v } })
  return () => scrollTop
}

function block(parent: Element, pos: string, top: number, height: number) {
  const p = document.createElement('p')
  p.setAttribute('data-sourcepos', pos)
  parent.append(p)
  box(p, top, height)
  return p
}

/** A preview scroll box with its top edge at 100 and one `[data-block-start]` group. */
function previewBox() {
  const viewport = document.createElement('div')
  const root = document.createElement('div')
  const group = document.createElement('div')
  group.setAttribute('data-block-start', '1')
  root.append(group)
  viewport.append(root)
  document.body.append(viewport)
  box(viewport, 100, 600)
  return { viewport, root, group }
}

/** A Pierre surface whose rows are `[line, top, height]`, inside `parent`. */
function surfaceWith(parent: Element, rows: Array<[number, number, number]>) {
  const surface = document.createElement('div')
  surface.className = 'pierre-surface'
  const host = document.createElement('diffs-container')
  const shadow = host.attachShadow({ mode: 'open' })
  for (const [line, top, height] of rows) {
    const row = document.createElement('div')
    row.setAttribute('data-line', String(line))
    shadow.append(row)
    box(row, top, height)
  }
  surface.append(host)
  parent.append(surface)
  box(surface, 100, 600)
  return { surface, shadow }
}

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

describe('topVisibleSourceBlock', () => {
  it('reads the crossing block’s lines and how far into it the edge sits', () => {
    const { viewport, root, group } = previewBox()
    block(group, '99:1-99:10', 20, 40)
    block(group, '101:1-101:900', 65, 63)
    expect(topVisibleSourceBlock(root, viewport)).toEqual({ line: 101, last: 101, fraction: 35 / 63 })
  })

  it('reads a multi-line block’s last line', () => {
    const { viewport, root, group } = previewBox()
    block(group, '10:1-14:3', 60, 80)
    expect(topVisibleSourceBlock(root, viewport)).toEqual({ line: 10, last: 14, fraction: 0.5 })
  })

  it('reads 0 for the first block below the edge', () => {
    const { viewport, root, group } = previewBox()
    block(group, '1:1-1:10', 0, 40)
    block(group, '3:1-4:12', 120, 30)
    expect(topVisibleSourceBlock(root, viewport)).toEqual({ line: 3, last: 4, fraction: 0 })
  })

  it('clamps a share to [0, 1)', () => {
    expect(clampBlockFraction(0.25)).toBe(0.25)
    expect(clampBlockFraction(-0.5)).toBe(0)
    expect(clampBlockFraction(Number.NaN)).toBe(0)
    expect(clampBlockFraction(Infinity)).toBe(0)
    expect(clampBlockFraction(1)).toBeLessThan(1)
    expect(clampBlockFraction(3)).toBeGreaterThan(0.99)
  })
})

describe('codeRowSpans', () => {
  it('measures each built row from the top edge, skipping rows with no height', () => {
    const viewport = document.createElement('div')
    document.body.append(viewport)
    box(viewport, 100, 600)
    const { surface, shadow } = surfaceWith(viewport, [[5, 80, 20], [6, 100, 40], [7, 140, 0]])
    const odd = document.createElement('div')
    odd.setAttribute('data-line', 'x')
    shadow.append(odd)
    box(odd, 0, 10)
    const spans = codeRowSpans(surface, viewport, surface)
    expect([...spans.entries()]).toEqual([[5, { top: -20, bottom: 0 }], [6, { top: 0, bottom: 40 }]])
  })
})

/**
 * A side-panel preview showing `pos` at `top`/`height` under an edge at 100, that
 * the test switches to Edit. `editor(rows)` then mounts the Pierre surface in the
 * same scroll box, its rows `[line, top, height]`.
 */
function previewThenEdit(pos: string, top: number, height: number) {
  const frames = manualFrames()
  const { viewport, root, group } = previewBox()
  block(group, pos, top, height)
  const ref = <T extends HTMLElement>(el: T | null) => ({ current: el }) as RefObject<T>
  const setEditing = vi.fn()
  const jumpToLine = vi.fn()
  const handle = { jumpToLine, focus: vi.fn() }
  const hook = renderHook(({ editing, revealEditor }) => useMarkdownPanelEditAtLine({
    editing, setEditing, guardDraft: async (proceed) => { proceed() }, isMarkdown: true, diffMode: false, fullscreen: false, revealEditor,
    previewRef: ref(root), sidePanelScrollRef: ref(viewport), fullscreenPreviewRef: ref<HTMLDivElement>(null), fullscreenBodyRef: ref<HTMLDivElement>(null),
  }), { initialProps: { editing: false, revealEditor: null as typeof handle | null } })
  const editor = (rows: Array<[number, number, number]>) => {
    root.remove()
    const { surface, shadow } = surfaceWith(viewport, rows)
    const scrollTop = scrollable(surface)
    hook.rerender({ editing: true, revealEditor: handle })
    return { surface, shadow, scrollTop }
  }
  return { ...hook, ...frames, jumpToLine, editor }
}

describe('useMarkdownPanelEditAtLine, Preview -> Edit keeps the share', () => {
  it('scrolls the editor the same share of the block’s rendered lines once the first line is at the top', async () => {
    const m = previewThenEdit('10:1-12:5', 60, 80)
    await act(async () => { m.result.current() })
    const e = m.editor([[10, 100, 20], [11, 120, 40], [12, 160, 20]])
    expect(m.jumpToLine).toHaveBeenCalledExactlyOnceWith(10, undefined, 'top')
    m.flush()
    expect(e.scrollTop()).toBe(40)
    expect(m.pending()).toBe(0)
  })

  it('keeps one long soft-wrapped line’s share', async () => {
    const m = previewThenEdit('101:1-101:900', 65, 63)
    await act(async () => { m.result.current() })
    const e = m.editor([[101, 100, 126]])
    m.flush()
    expect(e.scrollTop()).toBeCloseTo(70)
  })

  it('waits for the editor to align the first line before adding the share', async () => {
    const m = previewThenEdit('10:1-12:5', 60, 80)
    await act(async () => { m.result.current() })
    const e = m.editor([[10, 300, 20], [11, 320, 40], [12, 360, 20]])
    m.flush()
    expect(e.scrollTop()).toBe(0)
    expect(m.pending()).toBe(1)
    for (const [line, top] of [[10, 100], [11, 120], [12, 160]]) box(e.shadow.querySelector(`[data-line="${line}"]`)!, top, line === 11 ? 40 : 20)
    m.flush()
    expect(e.scrollTop()).toBe(40)
  })

  it('falls back to the first row’s height when the block’s last row is not built', async () => {
    const m = previewThenEdit('10:1-30:5', 60, 80)
    await act(async () => { m.result.current() })
    const e = m.editor([[10, 100, 20], [11, 120, 20]])
    m.flush()
    expect(e.scrollTop()).toBe(10)
  })

  it('adds nothing when the preview’s top block started below the edge', async () => {
    const m = previewThenEdit('10:1-12:5', 140, 80)
    await act(async () => { m.result.current() })
    const e = m.editor([[10, 100, 20], [11, 120, 40], [12, 160, 20]])
    expect(m.jumpToLine).toHaveBeenCalledExactlyOnceWith(10, undefined, 'top')
    expect(m.pending()).toBe(0)
    expect(e.scrollTop()).toBe(0)
  })

  it('gives up without scrolling once its frame budget is spent', async () => {
    const m = previewThenEdit('10:1-12:5', 60, 80)
    await act(async () => { m.result.current() })
    const e = m.editor([[11, 120, 40]])
    for (let i = 0; i < 100 && m.pending() > 0; i++) m.flush()
    expect(m.pending()).toBe(0)
    expect(e.scrollTop()).toBe(0)
  })

  it('drops the share when the user goes back to Preview before the line aligns', async () => {
    const m = previewThenEdit('10:1-12:5', 60, 80)
    await act(async () => { m.result.current() })
    const e = m.editor([[10, 300, 20]])
    m.flush()
    await act(async () => { m.result.current() })
    m.rerender({ editing: false, revealEditor: null })
    m.flush()
    expect(m.pending()).toBe(0)
    expect(e.scrollTop()).toBe(0)
  })
})

/**
 * A panel in Edit whose editor rows are `[line, top, height]` under an edge at 100,
 * switched to Preview; `render(pos, top, height)` then adds the preview block.
 */
function editThenPreview(rows: Array<[number, number, number]>) {
  const frames = manualFrames()
  const viewport = document.createElement('div')
  document.body.append(viewport)
  box(viewport, 100, 600)
  const scrollTop = scrollable(viewport)
  const { surface } = surfaceWith(viewport, rows)
  const root = { current: null } as { current: HTMLDivElement | null }
  const none = { current: null } as RefObject<HTMLDivElement>
  const setEditing = vi.fn()
  const hook = renderHook(({ editing }) => useMarkdownPanelEditAtLine({
    editing, setEditing, guardDraft: async (proceed) => { proceed() }, isMarkdown: true, diffMode: false, fullscreen: false, revealEditor: null,
    previewRef: root as RefObject<HTMLDivElement>, sidePanelScrollRef: { current: viewport } as RefObject<HTMLDivElement>, fullscreenPreviewRef: none, fullscreenBodyRef: none,
  }), { initialProps: { editing: true } })
  const toPreview = () => {
    surface.remove()
    const el = document.createElement('div')
    viewport.append(el)
    root.current = el
    hook.rerender({ editing: false })
  }
  const render = (pos: string, top: number, height: number) => {
    const g = document.createElement('div')
    g.setAttribute('data-block-start', '1')
    root.current!.append(g)
    block(g, pos, top, height)
  }
  return { ...hook, ...frames, toPreview, render, scrollTop }
}

describe('useMarkdownPanelEditAtLine, Edit -> Preview keeps the share', () => {
  it('puts the block top that share of its height above the edge', async () => {
    const m = editThenPreview([[41, 70, 20], [42, 90, 20], [43, 110, 20]])
    await act(async () => { m.result.current() })
    m.toPreview()
    m.render('41:1-43:5', 700, 90)
    m.flush()
    expect(m.scrollTop()).toBe(600 + 0.5 * 90)
    expect(m.pending()).toBe(0)
  })

  it('puts the block top at the edge when the block’s first row was not built', async () => {
    const m = editThenPreview([[42, 90, 20], [43, 110, 20]])
    await act(async () => { m.result.current() })
    m.toPreview()
    m.render('30:1-43:5', 700, 90)
    m.flush()
    expect(m.scrollTop()).toBe(600)
  })

  it('puts the block top at the edge when the editor’s top line opens the block', async () => {
    const m = editThenPreview([[42, 100, 20], [43, 120, 20]])
    await act(async () => { m.result.current() })
    m.toPreview()
    m.render('42:1-43:5', 700, 90)
    m.flush()
    expect(m.scrollTop()).toBe(600)
  })
})
