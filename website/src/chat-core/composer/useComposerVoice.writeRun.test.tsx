/**
 * The voice's run of writes (`lastWrite`): the value dictation last wrote into
 * the composer, what the composer held before the run's first write, and the
 * recognizer's words the last write carried. A caller that puts the field back
 * (the desktop agent's hands-free session) reads it to tell the voice's own
 * write from anyone else's, and takes the words from it, never from the field.
 *
 * The engine (`useVoiceInput`) is a fake that hands the hook's callbacks back
 * to the test, which plays the recogniser by calling them.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

type TranscriptParts = { parts: readonly string[]; finals: number }
type Opts = { onPartial?: (text: string, session: string | null, parts?: TranscriptParts) => void }

const fx = vi.hoisted(() => {
  const engine = {
    recording: false, transcribing: false, transport: null as 'stream' | 'batch' | null,
    streamEnabled: true, error: null as string | null, sessionOwner: 'slot-a' as string | null,
    toggle: () => {}, start: async () => {}, stop: () => {}, cancel: () => {}, prewarm: () => {},
    cut: (): boolean => true,
    level: 0, deviceLabel: '', deviceId: '', clearError: () => {}, partial: '',
    download: null, sampleRef: { current: {} }, switchDevice: () => {}, deviceSwitchIsLive: false,
    keptRecording: null, drainCancellable: false,
    muted: false, setMuted: (_m: boolean): boolean => true,
  }
  const captured = { opts: null as unknown }
  return { engine, captured }
})

vi.mock('../../hooks/useVoiceInput', () => ({
  useVoiceInput: (_onText: unknown, opts: unknown) => {
    fx.captured.opts = opts
    return fx.engine
  },
  voiceInputSupported: true,
}))
vi.mock('../../hooks/usePushToTalk', () => ({ usePushToTalk: () => ({ config: { enabled: false, mode: 'hybrid', binding: { code: 'AltRight' }, holdMs: 500 }, phase: 'idle', holding: false }) }))
vi.mock('../../hooks/voiceTranscriptInbox', () => ({ redeliverPending: () => {}, deliveringHeld: () => false }))
vi.mock('../../lib/haptic', () => ({ haptic: () => {} }))
vi.mock('../../api/client', () => ({ api: { sttConfig: vi.fn().mockResolvedValue({}), sttPolish: vi.fn() } }))

import { useComposerVoice, _resetMicOwner } from './useComposerVoice'

async function mount(draft: string) {
  const e = fx.engine
  Object.assign(e, { recording: false, transcribing: false, transport: null, error: null, partial: '', streamEnabled: true, sessionOwner: 'slot-a' })
  e.start = vi.fn(async () => { e.recording = true; e.transport = 'stream' })
  e.cancel = vi.fn(() => { e.recording = false; e.transcribing = false; e.transport = null })
  e.cut = vi.fn(() => true)
  const inputRef = { current: draft }
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  qc.setQueryData(['sttConfig'], { enabled: true, available: true, provider: 'local', streaming: true, submit_on_release: false, polish: false })
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  const view = renderHook(
    () => useComposerVoice({ sessionId: 'slot-a', inputRef, setInput: (v: string) => { inputRef.current = v }, onAutoSubmit: vi.fn() }),
    { wrapper },
  )
  const voice = () => view.result.current
  const start = async () => {
    await act(async () => { await voice().startVoice() })
    e.sessionOwner = 'slot-a'
    view.rerender()
  }
  await start()
  return {
    inputRef, voice, start,
    partial: (text: string) => {
      e.partial = text
      act(() => { (fx.captured.opts as Opts).onPartial?.(text, 'slot-a', { parts: [text], finals: 0 }) })
      view.rerender()
    },
    /** A segment the recogniser has finished. */
    segmentFinal: (text: string) => {
      e.partial = text
      act(() => { (fx.captured.opts as Opts).onPartial?.(text, 'slot-a', { parts: [text], finals: 1 }) })
      view.rerender()
    },
    /** The recogniser's words so far: *parts*, the first *finals* of them finished. */
    hear: (parts: string[], finals: number) => {
      e.partial = parts.join(' ')
      act(() => { (fx.captured.opts as Opts).onPartial?.(e.partial, 'slot-a', { parts, finals }) })
      view.rerender()
    },
    /** Someone other than the voice writes the composer, which reports it;
     *  `caret` is where the caret is afterwards. */
    other: (value: string, caret?: { start: number; end: number }) => {
      inputRef.current = value
      if (caret) voice().voiceCaretRef.current = caret
      act(() => { voice().noteComposerValue(value) })
      view.rerender()
    },
  }
}

beforeEach(() => { _resetMicOwner() })

describe('the voice run of writes', () => {
  it('holds what the field held before the first write and what the voice last wrote', async () => {
    const t = await mount('Hi')
    expect(t.voice().lastWrite()).toBeNull()
    t.partial('foo')
    expect(t.voice().lastWrite()).toEqual({ value: 'Hi foo', from: 'Hi', words: 'foo' })
    t.partial('foo bar')
    expect(t.voice().lastWrite()).toEqual({ value: 'Hi foo bar', from: 'Hi', words: 'foo bar' })
    expect(t.inputRef.current).toBe('Hi foo bar')
  })

  it('is no longer what the field holds once someone else wrote it', async () => {
    const t = await mount('Hi')
    t.partial('foo')
    t.other('')
    expect(t.voice().lastWrite()?.value).not.toBe(t.inputRef.current)
  })

  it('no longer knows where it began once someone else wrote between two of its writes', async () => {
    const t = await mount('Hi')
    t.partial('foo')
    t.other('Hi foo!', { start: 7, end: 7 })
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('Hi foo! bar')
    expect(t.voice().lastWrite()).toEqual({ value: 'Hi foo! bar', from: null, words: 'foo bar' })
  })

  it('carries the recognizer\'s words, not what the field gained, when it writes ahead of typed words', async () => {
    // The field reports no caret, as the desktop agent panel's does: the cancel
    // leaves dictation's caret where its rolled-back words began, ahead of the
    // word typed after it.
    const t = await mount('')
    t.partial('Hel')
    act(() => { t.voice().cancelVoice() })
    expect(t.inputRef.current).toBe('')
    t.other('Open')
    await t.start()
    t.partial('Open Calendar')
    expect(t.inputRef.current).toBe('Open Calendar Open')
    expect(t.voice().lastWrite()).toEqual({ value: 'Open Calendar Open', from: 'Open', words: 'Open Calendar' })
  })

  it('carries the whole utterance once a finished segment is followed by the next', async () => {
    const t = await mount('Hi')
    t.hear(['foo'], 0)
    t.hear(['foo'], 1)
    t.hear(['foo', 'bar'], 1)
    expect(t.inputRef.current).toBe('Hi foo bar')
    expect(t.voice().lastWrite()).toEqual({ value: 'Hi foo bar', from: 'Hi', words: 'foo bar' })
  })

  it('carries no words once a cancel took the voice\'s words back out', async () => {
    const t = await mount('Hi')
    t.partial('foo')
    act(() => { t.voice().cancelVoice() })
    expect(t.voice().lastWrite()).toEqual({ value: 'Hi', from: 'Hi', words: '' })
  })

  it('starts over when a send disarms the capture', async () => {
    const t = await mount('Hi')
    t.partial('foo')
    act(() => { t.voice().disarmForSend() })
    expect(t.voice().lastWrite()).toBeNull()
  })

  it('starts over when the utterance is cut on the same stream', async () => {
    const t = await mount('Hi')
    t.partial('foo')
    let cut = false
    act(() => { cut = t.voice().cutUtterance() })
    expect(cut).toBe(true)
    expect(t.voice().lastWrite()).toBeNull()
  })

  it('starts over when a new capture starts', async () => {
    const t = await mount('Hi')
    t.partial('foo')
    act(() => { t.voice().cancelVoice() })
    await t.start()
    expect(t.voice().lastWrite()).toBeNull()
  })
})
