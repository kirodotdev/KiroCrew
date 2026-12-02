import { act, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createRef, type ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'
import type { ComposerControl } from '../composerControl'
import { dashboardPickerSource } from '../dashboardPickerSource'
import { useComposerPickers } from '../../chat-core/composer/pickers'
import { useComposerEngine } from './engine'
import { usePlusMenu } from './attach'

/**
 * `placeCaret` is the one way the composer moves its caret after an edit. The
 * rich editor is a lazy chunk, so a placement made before it mounts waits and
 * lands when `markLexicalReady` reports the editor; these cases stand in for the
 * chunk with a control the test hands over itself.
 */

function fakeEditor() {
  const root = document.createElement('div')
  const setSelection = vi.fn()
  const control: ComposerControl = { focus: vi.fn(), getRootElement: () => root, getSelection: () => null, setSelection }
  return { control, setSelection }
}

async function nextFrames(count: number) {
  for (let frame = 0; frame < count; frame++) {
    await act(() => new Promise<void>(resolve => requestAnimationFrame(() => resolve())))
  }
}

type Engine = ReturnType<typeof useComposerEngine>

async function mountEditor(engine: Engine, control: ComposerControl) {
  act(() => {
    engine.lexicalControlRef.current = control
    engine.markLexicalReady()
  })
  await nextFrames(2)
}

describe('useComposerEngine placeCaret', () => {
  const render = () => renderHook(({ scope }) => useComposerEngine({ lexicalComposer: true, scopeKey: scope }), { initialProps: { scope: 'A' } })

  it('places the caret on the next frame when the editor is mounted', async () => {
    const { result } = render()
    const editor = fakeEditor()
    await mountEditor(result.current, editor.control)
    act(() => { result.current.placeCaret(4, 4, { focus: true }) })
    await nextFrames(2)
    expect(editor.setSelection).toHaveBeenCalledWith(4, 4, { focus: true })
  })

  it('holds a caret placed before the editor mounts and lands it on mount', async () => {
    const { result } = render()
    const onPlaced = vi.fn()
    act(() => { result.current.placeCaret(3, 3, { focus: true, onPlaced }) })
    await nextFrames(2)
    expect(onPlaced).not.toHaveBeenCalled()
    const editor = fakeEditor()
    await mountEditor(result.current, editor.control)
    expect(editor.setSelection).toHaveBeenCalledTimes(1)
    expect(editor.setSelection).toHaveBeenCalledWith(3, 3, { focus: true })
    expect(onPlaced).toHaveBeenCalledTimes(1)
  })

  it('lands only the newest of two placements made before the editor mounts', async () => {
    const { result } = render()
    act(() => { result.current.placeCaret(2) })
    act(() => { result.current.placeCaret(5) })
    await nextFrames(2)
    const editor = fakeEditor()
    await mountEditor(result.current, editor.control)
    expect(editor.setSelection.mock.calls).toEqual([[5, 5, undefined]])
  })

  it('drops a waiting caret when the composer switches to another session', async () => {
    const { result, rerender } = render()
    act(() => { result.current.placeCaret(3) })
    await nextFrames(2)
    rerender({ scope: 'B' })
    const editor = fakeEditor()
    await mountEditor(result.current, editor.control)
    expect(editor.setSelection).not.toHaveBeenCalled()
  })

  it('drops a waiting caret when the composer leaves its session and comes back', async () => {
    const { result, rerender } = render()
    act(() => { result.current.placeCaret(3, 3, { focus: true }) })
    await nextFrames(2)
    rerender({ scope: 'B' })
    rerender({ scope: 'A' })
    const editor = fakeEditor()
    await mountEditor(result.current, editor.control)
    expect(editor.setSelection).not.toHaveBeenCalled()
  })

  it('holds a caret placed again in the session it came back to', async () => {
    const { result, rerender } = render()
    act(() => { result.current.placeCaret(3) })
    rerender({ scope: 'B' })
    rerender({ scope: 'A' })
    act(() => { result.current.placeCaret(6) })
    await nextFrames(2)
    const editor = fakeEditor()
    await mountEditor(result.current, editor.control)
    expect(editor.setSelection.mock.calls).toEqual([[6, 6, undefined]])
  })

  it('lands nothing after the composer unmounts', async () => {
    const { result, unmount } = render()
    const engine = result.current
    act(() => { engine.placeCaret(3) })
    unmount()
    const editor = fakeEditor()
    engine.lexicalControlRef.current = editor.control
    engine.markLexicalReady()
    await nextFrames(2)
    expect(editor.setSelection).not.toHaveBeenCalled()
  })

  it('drops a waiting caret its caller cancelled', async () => {
    const { result } = render()
    let cancel = () => {}
    act(() => { cancel = result.current.placeCaret(3) })
    await nextFrames(2)
    cancel()
    const editor = fakeEditor()
    await mountEditor(result.current, editor.control)
    expect(editor.setSelection).not.toHaveBeenCalled()
  })
})

const pickerStub = {
  setSlashMenuOpen: vi.fn(), setFilePickerOpen: vi.fn(), setFileQuery: vi.fn(),
  setSkillPickerOpen: vi.fn(), setSkillQuery: vi.fn(), closePickers: vi.fn(),
} as unknown as ReturnType<typeof useComposerPickers>

function renderPlusMenu(value: string) {
  return renderHook(() => {
    const engine = useComposerEngine({ lexicalComposer: true, scopeKey: 'A' })
    const plus = usePlusMenu({
      pickers: pickerStub, value, onChange: vi.fn(), composerControl: engine.composerControl,
      placeCaret: engine.placeCaret, fileInputRef: createRef<HTMLInputElement>(), isTouchInput: () => false,
    })
    return { engine, plus }
  })
}

describe('the "+" menu trigger rows place their caret through placeCaret', () => {
  it('lands the caret after an @ mention started before the editor mounts', async () => {
    const { result } = renderPlusMenu('hello')
    act(() => result.current.plus.openTrigger('@'))
    await nextFrames(2)
    const editor = fakeEditor()
    await mountEditor(result.current.engine, editor.control)
    expect(editor.setSelection).toHaveBeenCalledWith(7, 7, { focus: true })
  })

  it('still places the caret when the draft already is the "/" the row writes', async () => {
    const { result } = renderPlusMenu('/')
    const editor = fakeEditor()
    await mountEditor(result.current.engine, editor.control)
    act(() => result.current.plus.openTrigger('/'))
    await nextFrames(2)
    expect(editor.setSelection).toHaveBeenCalledWith(1, 1, { focus: true })
  })
})

describe('a picked token places its caret through placeCaret', () => {
  it('lands the caret after a token picked before the editor mounts', async () => {
    const queryClient = new QueryClient()
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    const { result } = renderHook(() => {
      const engine = useComposerEngine({ lexicalComposer: true, scopeKey: 'A' })
      const pickers = useComposerPickers({
        source: dashboardPickerSource, typedCommandMenus: true, value: 'see @fo', onChange: vi.fn(),
        composerControl: engine.composerControl, placeCaret: engine.placeCaret, queryClient, slotId: null,
      })
      return { engine, pickers }
    }, { wrapper })
    act(() => result.current.pickers.applyPickedToken(/(^|[\s])@\S*$/, '@foo.ts '))
    await nextFrames(2)
    const editor = fakeEditor()
    await mountEditor(result.current.engine, editor.control)
    expect(editor.setSelection).toHaveBeenCalledWith(12, 12, { focus: true })
  })
})
