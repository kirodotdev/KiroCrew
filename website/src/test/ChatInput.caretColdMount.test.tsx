import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { createRef, useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { i18nT } from '../i18n/t'
import { clickOptimize } from './optimizeRow'
import { LAZY_COMPOSER_MOUNT } from './lazyComposerReady'
// Warm-up only: transforming these import graphs is the slow part, and paying
// it at collection keeps each case's fresh import inside the test budget.
// `vi.resetModules` clears module instances, not the transform cache.
import '../components/ChatInput'
import '../components/LexicalComposerInput'

/**
 * A caret can be placed before the rich editor exists: the Lexical composer is
 * a `React.lazy` chunk (components/chat-input/engine.tsx), so on a cold mount
 * `composerControl()` is null for as long as the chunk loads. A dictation
 * caret, an optimize write-back and an optimize cancel must each survive that
 * window and land once the editor mounts, with or without a voice host.
 *
 * Each case gets a fresh module graph, so the lazy boundary starts unloaded
 * whatever ran before, and the editor chunk is held behind a gate the test
 * opens. That makes "the restore frame ran before the editor mounted" a fact
 * of the test, not a race against the chunk's load time.
 */

type Selection = { start: number; end: number }

let openChunk: () => void = () => {}

async function loadComposer() {
  const { default: ChatInput } = await import('../components/ChatInput')
  const { ComposerVoiceSliceOverride } = await import('../chat-core/composer/Composer')
  const { renderWithProviders } = await import('./helpers')
  const caretRef = createRef<Selection | null>()
  const pendingRef = createRef<number | null>()
  caretRef.current = { start: 1, end: 1 }
  const composer = (value: string, slot = 'A') => (
    <ComposerVoiceSliceOverride inputProps={{ voiceCaretRef: caretRef, voicePendingCaretRef: pendingRef }}>
      <ChatInput value={value} onChange={vi.fn()} onSend={vi.fn()} lexicalComposer autoFocusKey={slot} />
    </ComposerVoiceSliceOverride>
  )
  return { renderWithProviders, composer, caretRef, pendingRef }
}

async function nextFrames(count: number) {
  for (let frame = 0; frame < count; frame++) {
    await act(() => new Promise<void>(resolve => requestAnimationFrame(() => resolve())))
  }
}

const editorMounted = () => document.querySelector('[data-lexical-composer]') !== null

/** Render with a caret armed, and let restore frames run while the chunk is held. */
async function armWhileChunkLoads(loaded: Awaited<ReturnType<typeof loadComposer>>, caret: number) {
  loaded.pendingRef.current = caret
  const view = loaded.renderWithProviders(loaded.composer('hello'))
  await nextFrames(2)
  expect(editorMounted(), 'the restore frame ran with the editor chunk still loading').toBe(false)
  expect(loaded.pendingRef.current).toBeNull()
  return view
}

function holdTheEditorChunk() {
  vi.resetModules()
  const gate = new Promise<void>(resolve => { openChunk = resolve })
  vi.doMock('../components/LexicalComposerInput', async (importOriginal) => {
    await gate
    return importOriginal()
  })
}

describe('ChatInput Lexical composer: a dictation caret armed before the editor mounts', () => {
  beforeEach(holdTheEditorChunk)

  it('lands the caret once the cold editor chunk mounts', async () => {
    const loaded = await loadComposer()
    await armWhileChunkLoads(loaded, 3)
    openChunk()
    await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
    await waitFor(() => expect(loaded.caretRef.current).toEqual({ start: 3, end: 3 }), LAZY_COMPOSER_MOUNT)
  })

  it('drops a waiting caret when the slot switches before the editor mounts', async () => {
    const loaded = await loadComposer()
    const { rerender } = await armWhileChunkLoads(loaded, 3)
    rerender(loaded.composer('hello', 'B'))
    openChunk()
    await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
    await nextFrames(3)
    expect(loaded.caretRef.current).not.toEqual({ start: 3, end: 3 })
  })

  it('drops a waiting caret when the draft changes before the editor mounts', async () => {
    const loaded = await loadComposer()
    const { rerender } = await armWhileChunkLoads(loaded, 3)
    rerender(loaded.composer('hello again'))
    openChunk()
    await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
    await nextFrames(3)
    expect(loaded.caretRef.current).not.toEqual({ start: 3, end: 3 })
  })

  it('lands a caret armed at mount when the editor chunk is already loaded', async () => {
    openChunk()
    const loaded = await loadComposer()
    const first = loaded.renderWithProviders(loaded.composer('hello'))
    await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
    first.unmount()
    loaded.pendingRef.current = 3
    loaded.renderWithProviders(loaded.composer('hello'))
    await waitFor(() => expect(loaded.caretRef.current).toEqual({ start: 3, end: 3 }), LAZY_COMPOSER_MOUNT)
    expect(loaded.pendingRef.current).toBeNull()
  })

  it('lands a caret armed by a splice into a mounted editor', async () => {
    openChunk()
    const loaded = await loadComposer()
    const { rerender } = loaded.renderWithProviders(loaded.composer('hello'))
    await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
    loaded.pendingRef.current = 9
    rerender(loaded.composer('hello there'))
    await waitFor(() => expect(loaded.caretRef.current).toEqual({ start: 9, end: 9 }), LAZY_COMPOSER_MOUNT)
    expect(loaded.pendingRef.current).toBeNull()
  })
})

const ORIGINAL = 'my prompt'
const OPTIMIZED = 'a much better prompt'
const optimizeAnswers: Array<(body: unknown) => void> = []

/** A composer with no voice host, holding its own draft. */
async function loadPlainComposer() {
  const { default: ChatInput } = await import('../components/ChatInput')
  const { renderWithProviders } = await import('./helpers')
  function Host() {
    const [value, setValue] = useState(ORIGINAL)
    return (
      <>
        <ChatInput value={value} onChange={setValue} onSend={vi.fn()} connected lexicalComposer />
        <output data-testid="value">{value}</output>
      </>
    )
  }
  renderWithProviders(<Host />)
}

async function editorAfterTheChunkLoads() {
  openChunk()
  return screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
}

describe('ChatInput Lexical composer without a voice host: an optimize caret placed before the editor mounts', () => {
  beforeEach(() => {
    holdTheEditorChunk()
    optimizeAnswers.length = 0
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (typeof url === 'string' && url.includes('/api/optimizer/optimize')) {
        return new Promise((resolve, reject) => {
          init?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
          optimizeAnswers.push(body => resolve({ ok: true, json: async () => body }))
        })
      }
      return Promise.resolve({ ok: true, json: async () => [] })
    }))
  })
  afterEach(() => { vi.unstubAllGlobals() })

  it('puts the caret after the optimized draft once the cold editor chunk mounts', async () => {
    await loadPlainComposer()
    clickOptimize()
    await waitFor(() => expect(optimizeAnswers).toHaveLength(1), LAZY_COMPOSER_MOUNT)
    act(() => optimizeAnswers[0]({ changed: true, optimized: OPTIMIZED }))
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(OPTIMIZED), LAZY_COMPOSER_MOUNT)
    await nextFrames(2)
    expect(editorMounted(), 'the caret was placed with the editor chunk still loading').toBe(false)
    const editor = await editorAfterTheChunkLoads()
    await waitFor(() => expect(editor).toHaveFocus(), LAZY_COMPOSER_MOUNT)
  })

  it('puts the caret back in the draft after a cancel made before the cold editor chunk mounts', async () => {
    await loadPlainComposer()
    clickOptimize()
    await waitFor(() => expect(optimizeAnswers).toHaveLength(1), LAZY_COMPOSER_MOUNT)
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.chatInput.cancel_optimizing') }))
    await nextFrames(2)
    expect(editorMounted(), 'the cancel ran with the editor chunk still loading').toBe(false)
    const editor = await editorAfterTheChunkLoads()
    await waitFor(() => expect(editor).toHaveFocus(), LAZY_COMPOSER_MOUNT)
    expect(screen.getByTestId('value').textContent).toBe(ORIGINAL)
  })
})

let failChunk: () => void = () => {}

describe('ChatInput Lexical composer: a held caret when the editor chunk fails to load', () => {
  beforeEach(() => {
    vi.resetModules()
    const gate = new Promise<void>(resolve => { failChunk = resolve })
    vi.doMock('../components/LexicalComposerInput', async () => {
      await gate
      throw new Error('editor chunk failed to load')
    })
    vi.spyOn(console, 'error').mockImplementation(() => {})
    optimizeAnswers.length = 0
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (typeof url === 'string' && url.includes('/api/optimizer/optimize')) {
        return new Promise(resolve => { optimizeAnswers.push(body => resolve({ ok: true, json: async () => body })) })
      }
      return Promise.resolve({ ok: true, json: async () => [] })
    }))
  })
  afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

  it('lands a dictation caret and focus on the textarea fallback that replaces the failed editor', async () => {
    const loaded = await loadComposer()
    await armWhileChunkLoads(loaded, 3)
    failChunk()
    const textarea = await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT) as HTMLTextAreaElement
    expect(textarea.tagName).toBe('TEXTAREA')
    await waitFor(() => expect(loaded.caretRef.current).toEqual({ start: 3, end: 3 }), LAZY_COMPOSER_MOUNT)
    expect(textarea.selectionStart).toBe(3)
    expect(textarea.selectionEnd).toBe(3)
    await waitFor(() => expect(textarea).toHaveFocus(), LAZY_COMPOSER_MOUNT)
  })

  it('lands the caret and focus on the textarea fallback that replaces the failed editor', async () => {
    await loadPlainComposer()
    clickOptimize()
    await waitFor(() => expect(optimizeAnswers).toHaveLength(1), LAZY_COMPOSER_MOUNT)
    act(() => optimizeAnswers[0]({ changed: true, optimized: OPTIMIZED }))
    await waitFor(() => expect(screen.getByTestId('value').textContent).toBe(OPTIMIZED), LAZY_COMPOSER_MOUNT)
    await nextFrames(2)
    expect(document.querySelector('textarea'), 'the caret was placed with the editor chunk still loading').toBeNull()
    failChunk()
    const textarea = await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT) as HTMLTextAreaElement
    expect(textarea.tagName).toBe('TEXTAREA')
    await waitFor(() => expect(textarea).toHaveFocus(), LAZY_COMPOSER_MOUNT)
    expect(textarea.selectionStart).toBe(OPTIMIZED.length)
    expect(textarea.selectionEnd).toBe(OPTIMIZED.length)
  })
})
