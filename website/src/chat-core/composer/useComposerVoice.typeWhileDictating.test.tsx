/**
 * Typing while a streaming dictation is live.
 *
 * Every partial rebuilds the dictated words from the text as it stood when the
 * dictation began. The composer stays editable: any edit makes the words
 * dictated so far the user's own, and the next words go at the user's caret.
 *
 * The engine (`useVoiceInput`) is a fake that hands the hook's callbacks back to
 * the test, which plays the recogniser by calling them.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

type TranscriptParts = { parts: readonly string[]; finals: number }
type Delivery = (
  text: string,
  sessionId: string | null,
  origin: 'stream' | 'batch',
  parts?: TranscriptParts,
) => void
type Opts = {
  onPartial?: (text: string, session: string | null, parts?: TranscriptParts) => void
  onEndpoint?: (nextBegan: boolean, beganAt?: number) => void
  onCaptureStop?: () => void
}
type Caret = { start: number; end: number }

const fx = vi.hoisted(() => {
  const engine = {
    recording: false, transcribing: false, transport: null as 'stream' | 'batch' | null,
    streamEnabled: true, error: null as string | null, sessionOwner: 'slot-a' as string | null,
    toggle: () => {}, start: async () => {}, stop: () => {}, cancel: () => {}, prewarm: () => {},
    level: 0, deviceLabel: '', deviceId: '', clearError: () => {}, partial: '',
    download: null, sampleRef: { current: {} }, switchDevice: () => {}, deviceSwitchIsLive: false,
    keptRecording: null, drainCancellable: false,
    muted: false, setMuted: (_m: boolean): boolean => true,
  }
  const captured = { onText: null as unknown, opts: null as unknown }
  return { engine, captured }
})

vi.mock('../../hooks/useVoiceInput', () => ({
  useVoiceInput: (onText: unknown, opts: unknown) => {
    fx.captured.onText = onText
    fx.captured.opts = opts
    return fx.engine
  },
  voiceInputSupported: true,
}))
vi.mock('../../hooks/usePushToTalk', () => ({ usePushToTalk: () => ({ config: { enabled: false, mode: 'hybrid', binding: { code: 'AltRight' }, holdMs: 500 }, phase: 'idle', holding: false }) }))
vi.mock('../../hooks/voiceTranscriptInbox', () => ({ redeliverPending: () => {}, deliveringHeld: () => false }))
vi.mock('../../lib/haptic', () => ({ haptic: () => {} }))
vi.mock('../../api/client', () => ({ api: { sttConfig: vi.fn().mockResolvedValue({}), sttPolish: vi.fn() } }))

import { useComposerVoice, composerVoiceInputProps, _resetMicOwner } from './useComposerVoice'
import { api } from '../../api/client'

/**
 * One composer over a caller-owned draft. `lagging` makes `inputRef` trail
 * `setInput` the way a host does that renders a frame behind its state.
 */
async function mount({ draft = '', caret, submitOnRelease = false, lagging = false, polish = false, autoStart = true }: {
  draft?: string; caret?: Caret; submitOnRelease?: boolean; lagging?: boolean; polish?: boolean; autoStart?: boolean
} = {}) {
  const e = fx.engine
  Object.assign(e, { recording: false, transcribing: false, transport: null, error: null, partial: '', streamEnabled: true, sessionOwner: 'slot-a' })
  e.start = vi.fn(async () => { e.recording = true; e.transport = 'stream' })
  e.stop = vi.fn(() => { e.recording = false; e.transcribing = true })
  e.cancel = vi.fn(() => { e.recording = false; e.transcribing = false; e.transport = null })
  const inputRef = { current: draft }
  const writes: string[] = []
  const onAutoSubmit = vi.fn()
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  qc.setQueryData(['sttConfig'], { enabled: true, available: true, provider: 'local', streaming: true, submit_on_release: submitOnRelease, polish })
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  const view = renderHook(
    () => useComposerVoice({
      sessionId: 'slot-a',
      inputRef,
      setInput: (v: string) => { writes.push(v); if (!lagging) inputRef.current = v },
      onAutoSubmit,
    }),
    { wrapper },
  )
  if (autoStart) {
    await act(async () => { await view.result.current.startVoice() })
    e.sessionOwner = 'slot-a'
    view.rerender()
  }
  if (caret) view.result.current.voiceCaretRef.current = caret
  const voice = () => view.result.current
  return {
    view, inputRef, writes, onAutoSubmit, e,
    /** A recogniser hypothesis; the cumulative transcript so far. The host
     * then renders, as it does after every write. */
    partial: (text: string, parts: TranscriptParts = { parts: [text], finals: 0 }) => {
      e.partial = text
      act(() => { (fx.captured.opts as Opts).onPartial?.(text, 'slot-a', parts) })
      view.rerender()
    },
    /** A segment that the recogniser has finished. */
    segmentFinal: (text: string, parts: TranscriptParts = { parts: [text], finals: 1 }) => {
      e.partial = text
      act(() => { (fx.captured.opts as Opts).onPartial?.(text, 'slot-a', parts) })
      view.rerender()
    },
    /** The close-time final of a stream that ended while recording. */
    final: (text: string, parts: TranscriptParts = { parts: [text], finals: 1 }) =>
      act(() => { (fx.captured.onText as Delivery)(text, 'slot-a', 'stream', parts) }),
    /** The user edits the composer; `caret` is where their caret is afterwards.
     * The composer then reports its new value, as it does on every change. */
    type: (value: string, at?: Caret) => {
      inputRef.current = value
      if (at) voice().voiceCaretRef.current = at
      act(() => { voice().noteComposerValue(value) })
    },
    /** The host renders `value` and reports it, as the composer does after
     * every change. A lagging host calls this a frame after the write. */
    render: (value: string) => {
      inputRef.current = value
      act(() => { voice().noteComposerValue(value) })
      view.rerender()
    },
    /** The semantic endpointer judged the utterance complete. */
    endpoint: (nextBegan = false, beganAt?: number) => act(() => { (fx.captured.opts as Opts).onEndpoint?.(nextBegan, beganAt) }),
    cancel: () => act(() => { voice().cancelVoice() }),
    stop: (intent?: 'finish') => act(() => { voice().stopVoice(intent) }),
    pending: () => voice().voicePendingCaretRef.current,
    voice,
  }
}

beforeEach(() => { _resetMicOwner() })

describe('typing outside the dictated words', () => {
  it('keeps text typed after them, past a gap, while later partials land', async () => {
    const t = await mount({ draft: 'Hi\n\nSig', caret: { start: 2, end: 2 } })
    t.partial('foo')
    expect(t.inputRef.current).toBe('Hi foo\n\nSig')
    t.type('Hi foo\n\nSig ps')
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('Hi foo\n\nSig ps')
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('Hi foo bar\n\nSig ps')
  })

  it('keeps text typed before them and dictates at the caret', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    t.type('XHi foo', { start: 1, end: 1 })
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('XHi foo')
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('X bar Hi foo')
  })

  it('keeps dictating after the words once the caret is back at their end', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    t.type('XHi foo', { start: 7, end: 7 })
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('XHi foo')
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('XHi foo bar')
  })
})

describe('typing that touches the dictated words', () => {
  it('commits them when typed at their end, so speech continues after the typing', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    t.type('Hi foo!', { start: 7, end: 7 })
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('Hi foo!')
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('Hi foo! bar')
    t.partial('foo bar baz', { parts: ['foo bar', 'baz'], finals: 1 })
    expect(t.inputRef.current).toBe('Hi foo! bar baz')
  })

  it('keeps a fix made inside them and never writes a committed word twice', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo bar')
    t.type('Hi fu bar', { start: 9, end: 9 })
    t.partial('foo bar baz')
    expect(t.inputRef.current).toBe('Hi fu bar')
    t.segmentFinal('foo bar baz')
    expect(t.inputRef.current).toBe('Hi fu bar baz')
    t.partial('foo bar bazz', { parts: ['foo bar baz', 'bazz'], finals: 1 })
    expect(t.inputRef.current).toBe('Hi fu bar baz bazz')
  })

  it('replaces a live selection with the next words after an edit', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    t.type('Hi foo AB CD', { start: 7, end: 9 })
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('Hi foo AB CD')
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('Hi foo bar CD')
    expect(t.pending()).toBe(10)
  })

  it('dictates at the live caret after a partial that added no words', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    t.type('Hi foo bar', { start: 0, end: 2 })
    t.partial('fooo')
    expect(t.writes).toEqual(['Hi foo'])
    t.voice().voiceCaretRef.current = { start: 10, end: 10 }
    t.partial('fooo please')
    expect(t.inputRef.current).toBe('Hi foo bar')
    t.segmentFinal('fooo please')
    expect(t.inputRef.current).toBe('Hi foo bar o please')
  })

  it('dictates at a caret moved into the text after a partial that added no words', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    t.type('Hi foo bar', { start: 0, end: 2 })
    t.partial('fooo')
    t.voice().voiceCaretRef.current = { start: 2, end: 2 }
    t.partial('fooo please')
    expect(t.inputRef.current).toBe('Hi foo bar')
    t.segmentFinal('fooo please')
    expect(t.inputRef.current).toBe('Hi o please foo bar')
    expect(t.pending()).toBe(11)
  })

  it('lands a connection-loss final at the live caret after a partial that added no words', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    t.type('Hi foo bar', { start: 0, end: 2 })
    t.partial('fooo')
    t.voice().voiceCaretRef.current = { start: 10, end: 10 }
    t.final('fooo please')
    expect(t.inputRef.current).toBe('Hi foo bar o please')
  })

  it('keeps rewriting words dictated over a selection of the same text after the caret moves', async () => {
    const t = await mount({ draft: 'foo bar', caret: { start: 0, end: 3 } })
    t.partial('foo')
    t.voice().voiceCaretRef.current = { start: 7, end: 7 }
    t.partial('foo baz')
    expect(t.inputRef.current).toBe('foo baz bar')
  })

  it('lands a connection-loss final over words dictated over a selection of the same text', async () => {
    const t = await mount({ draft: 'foo bar', caret: { start: 0, end: 3 } })
    t.partial('foo')
    t.voice().voiceCaretRef.current = { start: 7, end: 7 }
    t.final('foo baz')
    expect(t.inputRef.current).toBe('foo baz bar')
  })

  it('keeps the dictated words deleted when the user removes them before the next partial', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    t.type('Hi', { start: 2, end: 2 })
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('Hi')
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('Hi bar')
  })

  it('keeps edits on both sides of the dictated words and dictates at the caret', async () => {
    const t = await mount({ draft: 'Hi\n\nSig', caret: { start: 2, end: 2 } })
    t.partial('foo')
    t.type('XHi foo\n\nSig ps', { start: 15, end: 15 })
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('XHi foo\n\nSig ps')
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('XHi foo\n\nSig ps bar')
  })

  it('dictates at the deletion point when the caret is at the start of a repeated word', async () => {
    const t = await mount({ draft: 'A foo B', caret: { start: 2, end: 2 } })
    t.partial('foo')
    expect(t.inputRef.current).toBe('A foo foo B')
    t.type('A foo B', { start: 2, end: 2 })
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('A foo B')
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('A bar foo B')
  })

  it('dictates at the deletion point at the start of the draft', async () => {
    const t = await mount({ draft: 'foo B', caret: { start: 0, end: 0 } })
    t.partial('foo')
    expect(t.inputRef.current).toBe('foo foo B')
    t.type('foo B', { start: 0, end: 0 })
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('foo B')
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('bar foo B')
  })

  it('never takes over a typed word after the caret moves onto an earlier copy of it', async () => {
    const t = await mount({ draft: 'x foo', caret: { start: 5, end: 5 } })
    t.partial('foo')
    expect(t.inputRef.current).toBe('x foo foo')
    t.type('x foo', { start: 5, end: 5 })
    t.voice().voiceCaretRef.current = { start: 1, end: 1 }
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('x foo')
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('x bar foo')
    t.cancel()
    expect(t.inputRef.current).toBe('x foo')
  })

  it('dictates at the deletion point when the deleted words repeat a word after them', async () => {
    const t = await mount({ draft: 'A foo B', caret: { start: 1, end: 1 } })
    t.partial('foo')
    expect(t.inputRef.current).toBe('A foo foo B')
    t.type('A foo B', { start: 1, end: 1 })
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('A foo B')
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('A bar foo B')
  })

  it('holds a revised segment that repeats typed words until it is final', async () => {
    const t = await mount({ draft: 'I said yes\n\nok', caret: { start: 10, end: 10 } })
    t.partial('yes')
    expect(t.inputRef.current).toBe('I said yes yes\n\nok')
    t.type('XI said yes\n\nok!', { start: 16, end: 16 })
    t.partial('yeah please')
    expect(t.inputRef.current).toBe('XI said yes\n\nok!')
    t.segmentFinal('yeah please')
    expect(t.inputRef.current).toBe('XI said yes\n\nok! yeah please')
    t.cancel()
    expect(t.inputRef.current).toBe('XI said yes\n\nok!')
  })

  it('keeps the first visible taken prefix across a second edit', async () => {
    const t = await mount()
    t.partial('hello')
    t.type('hello!', { start: 6, end: 6 })
    t.partial('hello world')
    expect(t.inputRef.current).toBe('hello!')
    t.type('hello!!', { start: 7, end: 7 })
    t.segmentFinal('hello world')
    expect(t.inputRef.current).toBe('hello!! world')
  })

  it('keeps the first visible taken prefix when composition starts later', async () => {
    const t = await mount()
    t.partial('hello')
    t.type('hello!', { start: 6, end: 6 })
    t.partial('hello world')
    act(() => { t.voice().setVoiceComposing(true) })
    t.final('hello world')
    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.inputRef.current).toBe('hello! world')
  })

  it('keeps the first visible taken prefix across three edits', async () => {
    const t = await mount()
    t.partial('hello')
    t.type('hello!', { start: 6, end: 6 })
    t.partial('hello world')
    t.type('hello!!', { start: 7, end: 7 })
    t.partial('hello world again')
    t.type('hello!!!', { start: 8, end: 8 })
    t.segmentFinal('hello world again')
    expect(t.inputRef.current).toBe('hello!!! world again')
  })

  it('takes over the next segment after the previous remainder lands', async () => {
    const t = await mount()
    t.partial('hello')
    t.type('hello!', { start: 6, end: 6 })
    t.segmentFinal('hello world')
    expect(t.inputRef.current).toBe('hello! world')

    t.partial('hello world next', { parts: ['hello world', 'next'], finals: 1 })
    expect(t.inputRef.current).toBe('hello! world next')
    t.type('hello! world next!', { start: 18, end: 18 })
    t.partial('hello world next words', { parts: ['hello world', 'next words'], finals: 1 })
    t.segmentFinal('hello world next words', { parts: ['hello world', 'next words'], finals: 2 })
    expect(t.inputRef.current).toBe('hello! world next! words')
  })

  it('starts the next segment at the live selection after a completed remainder', async () => {
    const t = await mount()
    t.partial('hello')
    t.type('hello!', { start: 6, end: 6 })
    t.segmentFinal('hello world')
    expect(t.inputRef.current).toBe('hello! world')

    t.voice().voiceCaretRef.current = { start: 0, end: 5 }
    t.partial('hello world next', { parts: ['hello world', 'next'], finals: 1 })
    expect(t.inputRef.current).toBe('next! world')
  })

  it('starts the next segment at a moved live caret after a completed remainder', async () => {
    const t = await mount()
    t.partial('hello')
    t.type('hello!', { start: 6, end: 6 })
    t.segmentFinal('hello world')
    t.voice().voiceCaretRef.current = { start: 7, end: 7 }
    t.partial('hello world next', { parts: ['hello world', 'next'], finals: 1 })
    expect(t.inputRef.current).toBe('hello! next world')
  })

  it('keeps every typed word when edits on both sides surround words the draft repeats', async () => {
    const t = await mount({ draft: 'say yes\n\nyes ok', caret: { start: 7, end: 7 } })
    t.partial('yes')
    t.type('Xsay yes yes\n\nyes ok!', { start: 21, end: 21 })
    t.partial('yes sir')
    expect(t.inputRef.current).toBe('Xsay yes yes\n\nyes ok!')
    t.segmentFinal('yes sir')
    expect(t.inputRef.current).toBe('Xsay yes yes\n\nyes ok! sir')
    t.cancel()
    expect(t.inputRef.current).toBe('Xsay yes yes\n\nyes ok!')
  })

  it('keeps new words when the recogniser merges words the user took over', async () => {
    const t = await mount()
    t.partial('one hundred')
    t.type('one hundred!', { start: 12, end: 12 })
    t.partial('100 dollars')
    expect(t.inputRef.current).toBe('one hundred!')
    t.segmentFinal('100 dollars total')
    expect(t.inputRef.current).toBe('one hundred! 100 dollars total')
  })

  it('keeps revised words when a fatal stream close follows an edit', async () => {
    const t = await mount()
    t.partial('one hundred')
    t.type('one hundred!', { start: 12, end: 12 })
    t.partial('100 dollars total')
    expect(t.inputRef.current).toBe('one hundred!')

    act(() => { (fx.captured.opts as Opts).onCaptureStop?.() })
    t.final('100 dollars total')

    expect(t.inputRef.current).toBe('one hundred! 100 dollars total')
  })

  it('keeps a completed remainder when close introduces the next segment', async () => {
    const t = await mount()
    t.partial('foo')
    t.type('foo!', { start: 4, end: 4 })
    t.segmentFinal('foo bar', { parts: ['foo bar'], finals: 1 })
    expect(t.inputRef.current).toBe('foo! bar')

    t.final('foo bar baz', { parts: ['foo bar', 'baz'], finals: 1 })
    expect(t.inputRef.current).toBe('foo! bar baz')
  })

  it('lands a non-prefix revision whole after the user commits a partial word', async () => {
    const t = await mount()
    t.partial('hello wor')
    t.type('hello worX', { start: 10, end: 10 })
    t.partial('Hello world. How are you')
    expect(t.inputRef.current).toBe('hello worX')
    t.segmentFinal('Hello world. How are you')
    expect(t.inputRef.current).toBe('hello worX Hello world. How are you')
  })

  it('lands the exact suffix of a finished Thai segment', async () => {
    const t = await mount()
    t.partial('ฉัน')
    t.type('ฉัน!', { start: 4, end: 4 })
    t.segmentFinal('ฉันรักคุณ')
    expect(t.inputRef.current).toBe('ฉัน! รักคุณ')
  })

  it('holds a revised unspaced segment until its final lands whole', async () => {
    const t = await mount()
    t.partial('你号')
    t.type('你号！', { start: 3, end: 3 })
    t.partial('你好世界')
    expect(t.inputRef.current).toBe('你号！')
    t.segmentFinal('你好世界再见')
    expect(t.inputRef.current).toBe('你号！你好世界再见')
  })

  it('streams a later segment after an edit and Esc removes only that segment', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    t.type('Hi foo!', { start: 7, end: 7 })
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('Hi foo! bar')

    t.partial('foo bar baz', { parts: ['foo bar', 'baz'], finals: 1 })
    expect(t.inputRef.current).toBe('Hi foo! bar baz')
    t.cancel()
    expect(t.inputRef.current).toBe('Hi foo! bar')
  })

  it('streams the next segment after an edit between segments', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    t.type('Hi foo!', { start: 7, end: 7 })
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('Hi foo! bar')

    t.type('Hi foo! bar!', { start: 12, end: 12 })
    t.partial('foo bar baz', { parts: ['foo bar', 'baz'], finals: 1 })
    expect(t.inputRef.current).toBe('Hi foo! bar! baz')
    t.cancel()
    expect(t.inputRef.current).toBe('Hi foo! bar!')
  })

  it('keeps typing when the stream closes with a final while recording', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    t.type('Hi foo!', { start: 7, end: 7 })
    t.final('foo bar baz')
    expect(t.inputRef.current).toBe('Hi foo! bar baz')
  })
})

describe('the caret while dictation writes', () => {
  it('keeps later untouched segments at the capture insertion point after a caret click', async () => {
    const t = await mount({ draft: 'Hi tail', caret: { start: 2, end: 2 } })
    t.partial('foo')
    t.segmentFinal('foo')
    expect(t.inputRef.current).toBe('Hi foo tail')

    t.voice().voiceCaretRef.current = {
      start: t.inputRef.current.length,
      end: t.inputRef.current.length,
    }
    t.partial('foo bar', { parts: ['foo', 'bar'], finals: 1 })
    expect(t.inputRef.current).toBe('Hi foo bar tail')
  })

  it('follows the dictation from the end of the dictated words and from the first write', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    expect(t.pending()).toBe(6)
    t.partial('foo bar')
    expect(t.pending()).toBe(10)
  })

  it('keeps a caret inside a shrinking hypothesis within its replacement', async () => {
    const t = await mount({ draft: 'Please do this' })
    t.partial('hello')
    t.voice().voiceCaretRef.current = { start: 16, end: 16 }
    t.partial('hi')
    const caret = t.pending() as number
    const value = t.inputRef.current
    t.type(`${value.slice(0, caret)}!${value.slice(caret)}`)
    expect(t.inputRef.current).toBe('Please do this h!i')
  })

  it('keeps a caret at the end of dictation before a retained suffix', async () => {
    const t = await mount({ draft: 'Hi world', caret: { start: 3, end: 3 } })
    t.partial('hello')
    t.partial('hello there')
    const caret = t.pending() as number
    const value = t.inputRef.current
    t.type(`${value.slice(0, caret)}!${value.slice(caret)}`)
    expect(t.inputRef.current).toBe('Hi hello there! world')
  })

  it('leaves a caret before the dictated words where it is', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    t.type('Hi foo', { start: 1, end: 1 })
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('Hi foo bar')
    expect(t.pending()).toBe(1)
  })

  it('does not follow a caret at the start of the dictated words', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    t.type('Hi foo', { start: 2, end: 2 })
    t.partial('foo bar')
    expect(t.pending()).toBe(2)
  })

  it('shifts a selection after the dictated words by how much they grew', async () => {
    const t = await mount({ draft: 'Hi\n\nSig', caret: { start: 2, end: 2 } })
    t.partial('foo')
    t.type('Hi foo\n\nSig', { start: 8, end: 11 })
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('Hi foo bar\n\nSig')
    expect(t.pending()).toEqual({ start: 12, end: 15 })
  })

  it('keeps a suffix selected when an empty hypothesis restores selected draft text', async () => {
    const t = await mount({ draft: 'keep original tail', caret: { start: 5, end: 13 } })
    t.partial('hi')
    expect(t.inputRef.current).toBe('keep hi tail')

    t.voice().voiceCaretRef.current = { start: 8, end: 12 }
    t.partial('')

    const selection = t.pending() as Caret
    expect(selection).toEqual({ start: 14, end: 18 })
    expect(t.inputRef.current.slice(selection.start, selection.end)).toBe('tail')
    t.type(
      `${t.inputRef.current.slice(0, selection.start)}X${t.inputRef.current.slice(selection.end)}`,
      { start: selection.start + 1, end: selection.start + 1 },
    )
    expect(t.inputRef.current).toBe('keep original X')
  })

  it('keeps a selected replacement range across an empty segment', async () => {
    const t = await mount({ draft: 'keep original tail', caret: { start: 5, end: 13 } })
    t.partial('hi')
    expect(t.inputRef.current).toBe('keep hi tail')
    t.segmentFinal('', { parts: [''], finals: 1 })
    expect(t.inputRef.current).toBe('keep original tail')
    t.partial('hello', { parts: ['', 'hello'], finals: 1 })
    expect(t.inputRef.current).toBe('keep hello tail')
    expect(t.voice().editedDuringCapture).toBe(false)
  })

  it('keeps rewriting the dictated words while the user only selects them', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    t.type('Hi foo', { start: 3, end: 5 })
    t.partial('fu bar')
    expect(t.inputRef.current).toBe('Hi fu bar')
  })
})

describe('a host whose composer renders a frame behind', () => {
  it('keeps an edited remainder and the next partial after composition', async () => {
    const t = await mount({ lagging: true })
    t.partial('foo')
    t.render('foo')
    act(() => { t.voice().setVoiceComposing(true) })

    t.segmentFinal('foo bar', { parts: ['foo bar'], finals: 1 })
    t.partial('foo bar baz', { parts: ['foo bar', 'baz'], finals: 1 })
    act(() => { t.voice().setVoiceComposing(false) })

    expect(t.writes).toEqual(['foo', 'foo bar', 'foo bar baz'])
    t.render('foo bar baz')
    expect(t.inputRef.current).toBe('foo bar baz')
  })

  it('keeps an edited remainder when the next partial arrives before render', async () => {
    const t = await mount({ lagging: true })
    t.partial('foo')
    t.render('foo')
    t.type('foo!', { start: 4, end: 4 })

    t.segmentFinal('foo bar', { parts: ['foo bar'], finals: 1 })
    t.partial('foo bar baz', { parts: ['foo bar', 'baz'], finals: 1 })

    expect(t.writes).toEqual(['foo', 'foo! bar', 'foo! bar baz'])
    t.render('foo! bar baz')
    expect(t.inputRef.current).toBe('foo! bar baz')
  })

  it('keeps every own write until a lagging host commits the latest value', async () => {
    const t = await mount({ draft: 'Hi', lagging: true })
    t.partial('foo')
    t.render('Hi foo')

    t.partial('foo bar')
    t.segmentFinal('foo bar', { parts: ['foo bar'], finals: 1 })
    t.partial('foo bar baz', { parts: ['foo bar', 'baz'], finals: 1 })

    expect(t.writes).toEqual(['Hi foo', 'Hi foo bar', 'Hi foo bar baz'])
    expect(t.voice().editedDuringCapture).toBe(false)
    t.endpoint(true, 48_000)
    expect(t.onAutoSubmit.mock.calls).toEqual([[true, 48_000]])
    t.cancel()
    expect(t.writes.at(-1)).toBe('Hi')
  })

  it('keeps streaming through three writes before a lagging host renders', async () => {
    const t = await mount({ lagging: true })
    t.partial('a')
    t.partial('a b')
    t.partial('a b c')

    expect(t.writes).toEqual(['a', 'a b', 'a b c'])
    expect(t.voice().editedDuringCapture).toBe(false)
  })

  it('accepts a lagging own commit after a no-op signal', async () => {
    const t = await mount({ lagging: true })
    t.partial('one hundred')
    act(() => { t.voice().noteUserInput() })
    t.render('one hundred')
    t.partial('100 dollars')
    t.segmentFinal('100 dollars total')

    expect(t.writes).toEqual(['one hundred', '100 dollars', '100 dollars total'])
    expect(t.voice().editedDuringCapture).toBe(false)
  })

  it('keeps the user signal across a later lagging dictation write', async () => {
    const t = await mount({ lagging: true })
    t.partial('a')
    t.partial('a b')
    act(() => { t.voice().noteUserInput() })
    t.partial('a b c')
    t.type('a', { start: 1, end: 1 })

    expect(t.voice().editedDuringCapture).toBe(true)
    t.endpoint()
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
    const writes = [...t.writes]
    t.cancel()
    expect(t.inputRef.current).toBe('a')
    expect(t.writes).toEqual(writes)
  })

  it('treats a colliding user value as an edit in a lagging host', async () => {
    const t = await mount({ lagging: true })
    t.partial('a')
    t.partial('a b')
    act(() => { t.voice().noteUserInput() })
    t.type('a', { start: 1, end: 1 })

    expect(t.voice().editedDuringCapture).toBe(true)
    t.endpoint()
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
    const writes = [...t.writes]
    t.cancel()
    expect(t.inputRef.current).toBe('a')
    expect(t.writes).toEqual(writes)
  })

  it('keeps a completed remainder when a stopped lagging close adds a segment', async () => {
    const t = await mount({ lagging: true })
    t.partial('foo')
    t.render('foo')
    act(() => { t.voice().noteUserInput() })
    t.type('foo!', { start: 4, end: 4 })
    t.segmentFinal('foo bar', { parts: ['foo bar'], finals: 1 })
    expect(t.writes.at(-1)).toBe('foo! bar')

    t.stop()
    t.final('foo bar baz', { parts: ['foo bar', 'baz'], finals: 1 })
    expect(t.writes.at(-1)).toBe('foo! bar baz')
  })

  it.each([
    'file-only paste',
    'file drop',
    'empty-selection cut',
    'cancelled beforeinput',
  ])('ignores a no-op %s signal during an untouched capture', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    act(() => { t.voice().noteUserInput() })
    t.partial('foo bar')

    expect(t.inputRef.current).toBe('Hi foo bar')
    expect(t.voice().editedDuringCapture).toBe(false)
    t.endpoint()
    expect(t.onAutoSubmit).toHaveBeenCalledTimes(1)
    t.cancel()
    expect(t.inputRef.current).toBe('Hi')
  })

  it('does not double-write a revision after a no-op user-input signal', async () => {
    const t = await mount()
    t.partial('one hundred')
    act(() => { t.voice().noteUserInput() })
    t.partial('100 dollars')
    t.segmentFinal('100 dollars total')

    expect(t.inputRef.current).toBe('100 dollars total')
    expect(t.voice().editedDuringCapture).toBe(false)
  })

  it('does not read its own last write as an edit', async () => {
    const t = await mount({ draft: 'Hi', lagging: true })
    t.partial('foo')
    t.partial('foo bar')
    expect(t.writes).toEqual(['Hi foo', 'Hi foo bar'])
  })
})

describe('discarding with Esc', () => {
  it('does not leave a stale caret after an unchanged selection rollback', async () => {
    const t = await mount({ draft: 'foo bar', caret: { start: 0, end: 3 } })
    t.partial('foo')
    expect(t.inputRef.current).toBe('foo bar')
    expect(t.pending()).toBeNull()

    t.cancel()
    expect(t.inputRef.current).toBe('foo bar')
    expect(t.pending()).toBeNull()
    t.type('x bar', { start: 1, end: 1 })
    t.type('xy bar', { start: 2, end: 2 })
    expect(t.inputRef.current).toBe('xy bar')
  })

  it('removes every untouched segment from the capture', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    t.segmentFinal('foo')
    t.partial('foo bar', { parts: ['foo', 'bar'], finals: 1 })
    expect(t.inputRef.current).toBe('Hi foo bar')

    t.cancel()
    expect(t.inputRef.current).toBe('Hi')
  })

  it('keeps a pasted replacement made before another partial arrives', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    t.type('Hi foo revised', { start: 14, end: 14 })
    t.cancel()
    expect(t.inputRef.current).toBe('Hi foo revised')
  })

  it('leaves the draft as typed when text was typed before the dictated words', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    t.type('XHi foo', { start: 1, end: 1 })
    t.cancel()
    expect(t.inputRef.current).toBe('XHi foo')
  })

  it('removes only the words dictated since the last edit', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo bar')
    t.type('Hi fu bar', { start: 5, end: 5 })
    t.segmentFinal('foo bar baz')
    expect(t.inputRef.current).toBe('Hi fu baz bar')
    t.partial('foo bar baz qux', { parts: ['foo bar baz', 'qux'], finals: 1 })
    expect(t.inputRef.current).toBe('Hi fu baz qux bar')
    t.cancel()
    expect(t.inputRef.current).toBe('Hi fu baz bar')
  })

  it('keeps the typed text and the words it took over when more were dictated after it', async () => {
    const t = await mount({ draft: 'my note ' })
    t.partial('hello world')
    t.type('my note hello world mine', { start: 24, end: 24 })
    t.segmentFinal('hello world again')
    expect(t.inputRef.current).toBe('my note hello world mine again')
    t.partial('hello world again later', { parts: ['hello world again', 'later'], finals: 1 })
    expect(t.inputRef.current).toBe('my note hello world mine again later')
    t.cancel()
    expect(t.inputRef.current).toBe('my note hello world mine again')
  })
})

describe('letting go of the mic', () => {
  it('keeps a finalized untouched segment when the connection closes before protection', async () => {
    const t = await mount({ draft: 'draft' })
    t.partial('hello')
    t.segmentFinal('hello')
    expect(t.inputRef.current).toBe('draft hello')

    t.final('hello', { parts: ['hello'], finals: 1 })
    expect(t.inputRef.current).toBe('draft hello')
  })

  it('rewrites an untouched span when close promotes its last partial', async () => {
    const t = await mount()
    t.partial('foo')
    t.stop()
    t.final('foo', { parts: ['foo'], finals: 1 })
    expect(t.inputRef.current).toBe('foo')
  })

  it('rewrites an untouched span with a revised close-time final', async () => {
    const t = await mount()
    t.partial('foo')
    t.stop()
    t.final('foo bar', { parts: ['foo bar'], finals: 1 })
    expect(t.inputRef.current).toBe('foo bar')
  })

  it('rewrites an untouched span when fatal cleanup promotes its last partial', async () => {
    const t = await mount()
    t.partial('foo')
    act(() => { (fx.captured.opts as Opts).onCaptureStop?.() })
    t.final('foo', { parts: ['foo'], finals: 1 })
    expect(t.inputRef.current).toBe('foo')
  })

  it('lands a segmented first final after a cold-stop edit', async () => {
    const t = await mount({ draft: 'call later', caret: { start: 5, end: 5 } })
    t.stop()
    t.type('Hi, call later', { start: 14, end: 14 })

    const final = { parts: ['hello'], finals: 1 }
    t.segmentFinal('hello', final)
    expect(t.inputRef.current).toBe('Hi, call hello later')
    t.final('hello', final)
    expect(t.inputRef.current).toBe('Hi, call hello later')
  })

  it('lands a segmented first final after a cold stop with no edit', async () => {
    const t = await mount({ draft: 'call later', caret: { start: 5, end: 5 } })
    t.stop()

    const final = { parts: ['hello'], finals: 1 }
    t.segmentFinal('hello', final)
    expect(t.inputRef.current).toBe('call hello later')
    t.final('hello', final)
    expect(t.inputRef.current).toBe('call hello later')
  })

  it('lands only new segments after an all-final transcript is edited and stopped', async () => {
    const t = await mount()
    t.partial('foo')
    t.segmentFinal('foo')
    t.type('foo!', { start: 4, end: 4 })
    t.stop()

    const final = { parts: ['foo', 'bar'], finals: 2 }
    t.final('foo bar', final)
    expect(t.inputRef.current).toBe('foo! bar')
    t.final('foo bar', final)
    expect(t.inputRef.current).toBe('foo! bar')
  })

  it('keeps the draft unsent when text was typed before the first partial', async () => {
    const t = await mount({ draft: 'Hi', submitOnRelease: true })
    t.type('Hi revised', { start: 10, end: 10 })
    t.partial('foo')
    t.stop('finish')
    t.e.transcribing = false
    t.e.transport = null
    t.view.rerender()
    expect(t.inputRef.current).toBe('Hi revised foo')
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
  })

  it('lands the final words after text typed before the dictated words since the last partial', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    t.type('XHi foo', { start: 1, end: 1 })
    t.stop()
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('XHi foo')
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('X bar Hi foo')
  })

  it('keeps an edited draft unchanged when the drain has no new words', async () => {
    const t = await mount()
    t.partial('hello')
    t.type('heXllo', { start: 3, end: 3 })
    t.stop()
    t.partial('hello')
    expect(t.inputRef.current).toBe('heXllo')
    expect(t.voice().voiceCaretRef.current).toEqual({ start: 3, end: 3 })
  })

  it('replaces the frozen selection when the drain adds words at a bare anchor', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    t.type('Hi foo AB CD', { start: 7, end: 9 })
    t.stop()
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('Hi foo AB CD')
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('Hi foo bar CD')
  })

  it('does not rewrite an edited draft when stopped words retract', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    t.type('Hi foo AB CD', { start: 7, end: 9 })
    t.stop()
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('Hi foo AB CD')

    t.segmentFinal('foo')
    expect(t.inputRef.current).toBe('Hi foo AB CD')
  })

  it('lands the final words after a fix made inside the dictated words since the last partial', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    t.type('Hi fo', { start: 5, end: 5 })
    t.stop()
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('Hi fo')
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('Hi fo bar')
  })

  it('lands the final words at the caret the user left after a partial that added no words', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    t.type('Hi foo bar', { start: 0, end: 2 })
    t.partial('fooo')
    t.voice().voiceCaretRef.current = { start: 10, end: 10 }
    t.stop()
    t.partial('fooo please')
    expect(t.inputRef.current).toBe('Hi foo bar')
    t.segmentFinal('fooo please')
    expect(t.inputRef.current).toBe('Hi foo bar o please')
  })

  it('lands the final words over words dictated over a selection of the same text', async () => {
    const t = await mount({ draft: 'foo bar', caret: { start: 0, end: 3 } })
    t.partial('foo')
    t.voice().voiceCaretRef.current = { start: 7, end: 7 }
    t.stop()
    t.partial('foo baz')
    expect(t.inputRef.current).toBe('foo baz bar')
  })

  it('keeps the draft unsent when text was typed during a submit-on-release capture', async () => {
    const t = await mount({ draft: 'Hi', submitOnRelease: true })
    t.partial('foo')
    t.type('Hi foo!', { start: 7, end: 7 })
    t.stop('finish')
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('Hi foo!')
    t.segmentFinal('foo bar')
    t.e.transcribing = false
    t.e.transport = null
    t.view.rerender()
    expect(t.inputRef.current).toBe('Hi foo! bar')
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
  })

  it('keeps the draft unsent when a later partial took over text typed during a submit-on-release capture', async () => {
    const t = await mount({ draft: 'Hi', submitOnRelease: true })
    t.partial('foo')
    t.type('Hi foo!', { start: 7, end: 7 })
    t.partial('foo bar')
    expect(t.inputRef.current).toBe('Hi foo!')
    t.segmentFinal('foo bar')
    expect(t.inputRef.current).toBe('Hi foo! bar')
    t.stop('finish')
    t.e.transcribing = false
    t.e.transport = null
    t.view.rerender()
    expect(t.inputRef.current).toBe('Hi foo! bar')
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
  })

  it('keeps the draft unsent when the mic is clicked after an edit and before another partial', async () => {
    const t = await mount({ draft: 'Hi', submitOnRelease: true })
    t.partial('foo')
    t.type('Hi foo!', { start: 7, end: 7 })
    expect(composerVoiceInputProps(t.voice()).voiceEditedDuringCapture).toBe(true)
    t.stop('finish')
    t.e.transcribing = false
    t.e.transport = null
    t.view.rerender()
    expect(t.inputRef.current).toBe('Hi foo!')
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
  })

  it('keeps the draft unsent when the mic is clicked right after typing before the first partial', async () => {
    const t = await mount({ draft: 'Hi', submitOnRelease: true })
    t.type('Hi revised', { start: 10, end: 10 })
    t.stop('finish')
    t.final('foo')
    t.e.transcribing = false
    t.e.transport = null
    t.view.rerender()
    expect(t.inputRef.current).toBe('Hi revised foo')
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
  })

  it('sends a submit-on-release capture nobody typed into', async () => {
    const t = await mount({ draft: 'Hi', submitOnRelease: true })
    t.partial('foo')
    t.partial('foo bar')
    t.stop('finish')
    t.e.transcribing = false
    t.e.transport = null
    t.view.rerender()
    expect(t.onAutoSubmit).toHaveBeenCalledTimes(1)
  })
})

describe('the edited-during-capture signal', () => {
  it('stays off while only the dictation writes', async () => {
    const t = await mount({ draft: 'Hi', submitOnRelease: true })
    t.partial('foo')
    t.partial('foo bar')
    expect(t.voice().editedDuringCapture).toBe(false)
    expect(composerVoiceInputProps(t.voice()).voiceEditedDuringCapture).toBe(false)
  })

  it('turns on once an edit is taken over and clears when the next capture starts', async () => {
    const t = await mount({ draft: 'Hi', submitOnRelease: true })
    t.partial('foo')
    t.type('Hi foo!', { start: 7, end: 7 })
    t.partial('foo bar')
    expect(t.voice().editedDuringCapture).toBe(true)
    expect(composerVoiceInputProps(t.voice()).voiceEditedDuringCapture).toBe(true)
    t.cancel()
    t.view.rerender()
    await act(async () => { await t.voice().startVoice() })
    t.view.rerender()
    expect(t.voice().editedDuringCapture).toBe(false)
  })

  it('turns on when the user types, before any partial arrives', async () => {
    const t = await mount({ draft: 'Hi', submitOnRelease: true })
    t.type('Hi revised', { start: 10, end: 10 })
    expect(t.voice().editedDuringCapture).toBe(true)
  })

  it('turns on when text typed before the first partial is taken over', async () => {
    const t = await mount({ draft: 'Hi', submitOnRelease: true })
    t.type('Hi revised', { start: 10, end: 10 })
    t.partial('foo')
    expect(t.voice().editedDuringCapture).toBe(true)
  })
})

describe('an endpoint verdict', () => {
  it('keeps the draft unsent when text was typed before the first partial', async () => {
    const t = await mount({ draft: 'Hi' })
    t.type('Hi revised', { start: 10, end: 10 })
    t.partial('foo')
    t.endpoint()
    expect(t.inputRef.current).toBe('Hi revised foo')
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
  })

  it('keeps held speech as a draft when endpointing fires during composition', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    act(() => { t.voice().setVoiceComposing(true) })
    t.partial('foo')
    t.endpoint()
    expect(t.inputRef.current).toBe('Hi')
    expect(t.onAutoSubmit).not.toHaveBeenCalled()

    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.inputRef.current).toBe('Hi foo')
    t.endpoint()
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
  })

  it('sends a capture nobody typed into', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    t.endpoint()
    expect(t.onAutoSubmit).toHaveBeenCalledTimes(1)
  })

  it('keeps the draft unsent when a later partial took over text typed during the capture', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    t.type('Hi foo!', { start: 7, end: 7 })
    t.partial('foo bar')
    t.endpoint()
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
  })

  it('keeps the draft unsent when text was typed since the last partial', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    t.type('Hi foo!', { start: 7, end: 7 })
    t.endpoint()
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
  })

  it('keeps the draft unsent when the final took over text typed during the capture', async () => {
    const t = await mount({ draft: 'Hi' })
    t.partial('foo')
    t.type('Hi foo!', { start: 7, end: 7 })
    t.final('foo bar')
    t.endpoint()
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
  })
})

describe("dictation's own writes after a final while the mic is live", () => {
  const polishTo = (text: string) =>
    vi.mocked(api.sttPolish).mockResolvedValue({ ok: true, changed: true, text, original: '' } as never)
  const settlePolish = () => act(async () => { await new Promise(r => setTimeout(r, 0)) })

  it('polishes the dictated extent after the user moves the caret', async () => {
    polishTo('Hello world.')
    const t = await mount({ draft: 'Note', polish: true })
    t.partial('hello')
    t.voice().voiceCaretRef.current = { start: 0, end: 0 }
    t.final('hello world')
    await settlePolish()

    expect(t.inputRef.current).toBe('Note Hello world.')
    expect(t.pending()).toBe(0)
    expect(t.voice().voiceCaretRef.current).toEqual({ start: 0, end: 0 })
  })

  it('keeps the capture unedited when the polish rewrites the final, and the endpoint still sends', async () => {
    polishTo('Foo.')
    const t = await mount({ draft: 'Hi', polish: true })
    t.partial('foo')
    t.render('Hi foo')
    t.final('foo')
    await settlePolish()
    expect(t.writes).toEqual(['Hi foo', 'Hi Foo.'])
    t.render('Hi Foo.')
    expect(t.voice().editedDuringCapture).toBe(false)
    t.endpoint()
    expect(t.onAutoSubmit).toHaveBeenCalledTimes(1)
  })

  it('sends a submit-on-release capture whose live final was polished', async () => {
    polishTo('Foo.')
    const t = await mount({ draft: 'Hi', polish: true, submitOnRelease: true })
    t.partial('foo')
    t.render('Hi foo')
    t.final('foo')
    await settlePolish()
    t.render('Hi Foo.')
    t.voice().voiceCaretRef.current = { start: 7, end: 7 }
    t.partial('bar')
    t.render('Hi Foo. bar')
    t.stop('finish')
    t.e.transcribing = false
    t.e.transport = null
    t.view.rerender()
    expect(t.inputRef.current).toBe('Hi Foo. bar')
    expect(t.onAutoSubmit).toHaveBeenCalledTimes(1)
  })

  it('keeps the capture unedited on a host that renders each write a frame late', async () => {
    polishTo('Foo bar.')
    const t = await mount({ draft: 'Hi', polish: true, lagging: true })
    t.partial('foo')
    t.final('foo bar')
    t.render('Hi foo')
    t.render('Hi foo bar')
    await settlePolish()
    expect(t.writes).toEqual(['Hi foo', 'Hi foo bar', 'Hi Foo bar.'])
    t.render('Hi foo bar')
    t.render('Hi Foo bar.')
    expect(t.voice().editedDuringCapture).toBe(false)
    t.endpoint()
    expect(t.onAutoSubmit).toHaveBeenCalledTimes(1)
  })

  it('still marks an edit typed after the polished words', async () => {
    polishTo('Foo.')
    const t = await mount({ draft: 'Hi', polish: true })
    t.partial('foo')
    t.render('Hi foo')
    t.final('foo')
    await settlePolish()
    t.render('Hi Foo.')
    t.type('Hi Foo. ps', { start: 10, end: 10 })
    expect(t.voice().editedDuringCapture).toBe(true)
    t.endpoint()
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
  })
})

describe('a hands-free capture: one stream, many utterances, no polish', () => {
  const settle = () => act(async () => { await new Promise(r => setTimeout(r, 0)) })
  async function duplex(draft = '') {
    const t = await mount({ draft, polish: true, autoStart: false })
    ;(t.e as unknown as { cut: () => boolean }).cut = vi.fn(() => true)
    await act(async () => { await t.voice().startVoice({ duplex: true }) })
    t.e.sessionOwner = 'slot-a'
    t.view.rerender()
    return t
  }

  it('never sends its words to the AI cleanup, though the cleanup is on', async () => {
    vi.mocked(api.sttPolish).mockClear()
    const t = await duplex('Hi')
    t.partial('foo')
    t.final('foo bar')
    await settle()
    expect(t.inputRef.current).toBe('Hi foo bar')
    expect(api.sttPolish).not.toHaveBeenCalled()
  })

  it('a cut starts the next utterance after the field the host put back', async () => {
    const t = await duplex('Hi')
    t.partial('Kiro open Notes')
    expect(t.inputRef.current).toBe('Hi Kiro open Notes')
    // The session puts the field back to what it held, then cuts the stream.
    t.render('Hi')
    let cut = false
    act(() => { cut = t.voice().cutUtterance() })
    expect(cut).toBe(true)
    expect((t.e as unknown as { cut: () => boolean }).cut).toHaveBeenCalledTimes(1)
    expect(t.e.recording).toBe(true)
    t.partial('open Mail', { parts: ['open Mail'], finals: 0 })
    expect(t.inputRef.current).toBe('Hi open Mail')
    expect(t.voice().editedDuringCapture).toBe(false)
  })

  it('typing ends the capture, and its late final replaces the partial beside the typed text', async () => {
    const t = await duplex()
    t.partial('Here.')
    // The field reports no caret move: the last one is still the words' end.
    t.type('Here. please', { start: 5, end: 5 })
    expect(t.voice().editedDuringCapture).toBe(true)
    t.stop()
    t.final('Kuro.')
    expect(t.inputRef.current).toBe('Kuro. please')
  })

  it('later hypotheses rewrite the words in place while text typed before them stays', async () => {
    const t = await duplex('note')
    t.partial('call bob')
    t.type('Re: note call bob', { start: 4, end: 4 })
    t.partial('call Rob')
    expect(t.inputRef.current).toBe('Re: note call Rob')
    t.final('call Rob.')
    expect(t.inputRef.current).toBe('Re: note call Rob.')
  })

  it('a final that comes during a composition beside the words replaces them once it commits', async () => {
    const t = await duplex()
    t.partial('Here.')
    act(() => { t.voice().setVoiceComposing(true) })
    t.type('Here. ぷ')
    t.final('Kuro.')
    expect(t.inputRef.current).toBe('Here. ぷ')
    t.inputRef.current = 'Here. please'
    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.inputRef.current).toBe('Kuro. please')
  })

  it('the utterance a cut starts keeps its words through typing beside them too', async () => {
    const t = await duplex('Hi')
    t.partial('Kiro open Notes')
    t.render('Hi')
    act(() => { t.voice().cutUtterance() })
    t.partial('Here.', { parts: ['Here.'], finals: 0 })
    expect(t.inputRef.current).toBe('Hi Here.')
    t.type('Hi Here. please', { start: 8, end: 8 })
    t.stop()
    t.final('Kuro.')
    expect(t.inputRef.current).toBe('Hi Kuro. please')
  })

  it('a cut with no stream recording does nothing', async () => {
    const t = await mount({ autoStart: false })
    let cut = true
    act(() => { cut = t.voice().cutUtterance() })
    expect(cut).toBe(false)
  })
})

describe('an IME composition', () => {
  it('holds speech when composition was already open before streaming starts', async () => {
    const t = await mount({ autoStart: false })
    act(() => { t.voice().setVoiceComposing(true) })
    await act(async () => { await t.voice().startVoice() })
    t.e.sessionOwner = 'slot-a'
    t.view.rerender()

    t.partial('foo')
    expect(t.inputRef.current).toBe('')
    expect(t.writes).toEqual([])
    expect(t.voice().editedDuringCapture).toBe(true)

    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.inputRef.current).toBe('foo')
  })

  it('ignores a pre-capture composition whose editor was replaced', async () => {
    const t = await mount({ autoStart: false })
    t.voice().setVoiceCompositionCheck(() => false)
    act(() => { t.voice().setVoiceComposing(true) })
    await act(async () => { await t.voice().startVoice() })
    t.e.sessionOwner = 'slot-a'
    t.view.rerender()

    t.partial('foo')
    expect(t.inputRef.current).toBe('foo')
    expect(t.voice().editedDuringCapture).toBe(false)
  })

  it('ignores a composition that ended before streaming starts', async () => {
    const t = await mount({ autoStart: false })
    act(() => { t.voice().setVoiceComposing(true) })
    act(() => { t.voice().setVoiceComposing(false) })
    await act(async () => { await t.voice().startVoice() })
    t.e.sessionOwner = 'slot-a'
    t.view.rerender()

    t.partial('foo')
    expect(t.inputRef.current).toBe('foo')
    expect(t.voice().editedDuringCapture).toBe(false)
  })

  it('replays a later held segment when the taken segment adds nothing', async () => {
    const t = await mount()
    t.partial('hello')
    act(() => { t.voice().setVoiceComposing(true) })
    t.partial('hello world', { parts: ['hello', 'world'], finals: 1 })
    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.inputRef.current).toBe('hello world')
  })

  it('does not repeat an all-final transcript when the stream closes during composition', async () => {
    const t = await mount()
    t.partial('foo')
    t.segmentFinal('foo')
    expect(t.inputRef.current).toBe('foo')

    act(() => { t.voice().setVoiceComposing(true) })
    t.final('foo', { parts: ['foo'], finals: 1 })
    expect(t.inputRef.current).toBe('foo')
    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.inputRef.current).toBe('foo')
  })

  it('lands only the next segment when a cumulative final closes during composition', async () => {
    const t = await mount()
    t.partial('foo')
    t.segmentFinal('foo')
    expect(t.inputRef.current).toBe('foo')

    act(() => { t.voice().setVoiceComposing(true) })
    t.final('foo bar', { parts: ['foo', 'bar'], finals: 2 })
    expect(t.inputRef.current).toBe('foo')
    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.inputRef.current).toBe('foo bar')
  })

  it('holds partials until it ends, then writes the latest one', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    act(() => { t.voice().setVoiceComposing(true) })
    t.partial('foo bar')
    t.partial('foo bar baz')
    expect(t.inputRef.current).toBe('Hi foo')
    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.inputRef.current).toBe('Hi foo')
    t.segmentFinal('foo bar baz')
    expect(t.inputRef.current).toBe('Hi foo bar baz')
  })

  it('holds the stream final over a held partial and applies it once when it ends', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    act(() => { t.voice().setVoiceComposing(true) })
    t.partial('foo bar')
    t.final('foo bar baz')
    t.partial('foo bar qux')
    t.type('Hi foo你', { start: 7, end: 7 })
    expect(t.writes).toEqual(['Hi foo'])
    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.inputRef.current).toBe('Hi foo你bar baz')
    expect(t.writes).toEqual(['Hi foo', 'Hi foo你bar baz'])
  })

  it('replays a held final through the one-shot insert after the stream stops', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    act(() => { t.voice().setVoiceComposing(true) })
    t.partial('foo bar')
    t.final('foo bar baz')
    act(() => { (fx.captured.opts as Opts).onCaptureStop?.() })
    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.inputRef.current).toBe('Hi foo bar baz')
  })

  it('lands a stopped segment remainder once after the composition ends', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    act(() => { t.voice().setVoiceComposing(true) })
    t.type('Hi fooに', { start: 7, end: 7 })
    t.stop()
    t.final('foo bar baz')
    t.type('Hi foo日本', { start: 8, end: 8 })
    expect(t.inputRef.current).toBe('Hi foo日本')
    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.inputRef.current).toBe('Hi foo日本bar baz')
    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.inputRef.current).toBe('Hi foo日本bar baz')
  })

  it('refuses a restart until a held final lands after composition', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    act(() => { t.voice().setVoiceComposing(true) })
    t.final('foo bar')
    t.stop()
    t.e.transcribing = false
    t.e.transport = null
    t.view.rerender()
    vi.mocked(t.e.start).mockClear()

    await act(async () => { await t.voice().startVoice() })
    expect(t.e.start).not.toHaveBeenCalled()
    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.inputRef.current).toBe('Hi foo bar')

    await act(async () => { await t.voice().startVoice() })
    expect(t.e.start).toHaveBeenCalledTimes(1)
  })

  it('allows a restart after Esc cancels a pending composition delivery', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    act(() => { t.voice().setVoiceComposing(true) })
    t.final('foo bar')
    t.stop()
    t.cancel()
    t.e.transcribing = false
    t.e.transport = null
    t.view.rerender()
    vi.mocked(t.e.start).mockClear()

    await act(async () => { await t.voice().startVoice() })
    expect(t.e.start).toHaveBeenCalledTimes(1)
  })

  it('keeps an edited composition delivery as a draft', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 }, submitOnRelease: true })
    t.partial('foo')
    act(() => { t.voice().setVoiceComposing(true) })
    t.type('Hi foo日本', { start: 8, end: 8 })
    t.final('foo bar')
    t.stop('finish')
    act(() => { t.voice().setVoiceComposing(false) })
    t.e.transcribing = false
    t.e.transport = null
    t.view.rerender()
    expect(t.inputRef.current).toBe('Hi foo日本bar')
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
  })

  it('keeps a composition-open capture as a draft after delivery finishes', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 }, submitOnRelease: true })
    t.partial('foo')
    act(() => { t.voice().setVoiceComposing(true) })
    t.final('foo bar')
    t.stop('finish')
    act(() => { t.voice().setVoiceComposing(false) })
    t.e.transcribing = false
    t.e.transport = null
    t.view.rerender()
    expect(t.inputRef.current).toBe('Hi foo bar')
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
  })

  it('keeps a settled composition-open capture as a draft until delivery lands', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 }, submitOnRelease: true })
    t.partial('foo')
    act(() => { t.voice().setVoiceComposing(true) })
    t.final('foo bar')
    t.stop('finish')
    t.e.transcribing = false
    t.e.transport = null
    t.view.rerender()
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.inputRef.current).toBe('Hi foo bar')
    expect(t.onAutoSubmit).not.toHaveBeenCalled()
  })

  it('drops a pending insert and held delivery when the composer sends', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    act(() => { t.voice().setVoiceComposing(true) })
    t.final('foo bar')
    t.stop()
    t.e.transcribing = false
    t.e.transport = null
    t.view.rerender()
    act(() => { t.voice().disarmForSend() })
    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.inputRef.current).toBe('Hi foo')
    expect(t.writes).toEqual(['Hi foo'])
  })

  it('holds a new capture behind a composition that is still open', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    act(() => { t.voice().setVoiceComposing(true) })
    t.cancel()
    t.view.rerender()
    await act(async () => { await t.voice().startVoice() })
    t.partial('foo')
    expect(t.inputRef.current).toBe('Hi')
    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.inputRef.current).toBe('Hi foo')
  })

  it('writes nothing when no partial arrived during the composition', async () => {
    const t = await mount({ draft: 'Hi', caret: { start: 2, end: 2 } })
    t.partial('foo')
    act(() => { t.voice().setVoiceComposing(true) })
    act(() => { t.voice().setVoiceComposing(false) })
    expect(t.writes).toEqual(['Hi foo'])
  })
})
