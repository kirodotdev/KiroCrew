/**
 * `useMarkdownPanelEditAtLine`: Preview -> Edit hands the editor the source line
 * at the top of the preview, aligned to the top, once the editor handle arrives.
 * Layout is stubbed per element: happy-dom has no layout engine.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import type { RefObject } from 'react'
import { useMarkdownPanelEditAtLine } from '../components/useMarkdownPanelEditAtLine'

afterEach(() => { document.body.replaceChildren() })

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
