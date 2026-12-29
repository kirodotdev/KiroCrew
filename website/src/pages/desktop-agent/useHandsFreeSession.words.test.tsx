/**
 * The words the desktop agent's hands-free session judges and keeps for a
 * press (`useHandsFreeSession.ts`): the recognizer's transcript the voice wrote
 * (`DictationWriteRun.words`), never what the field gained. Runs the real
 * composer voice (`useComposerVoice`) over a fake engine that the test plays as
 * the recognizer, since where dictation lands in the field is the composer's:
 * the panel's field reports no caret, so a cancel leaves dictation's caret
 * where its words began, and the next capture writes there, ahead of what was
 * typed since. Fake timers hold every wait of the session.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

type TranscriptParts = { parts: readonly string[]; finals: number }
type Opts = {
  onPartial?: (text: string, session: string | null, parts: TranscriptParts) => void
  onEndpoint?: (nextBegan: boolean) => void
  onCaptureStop?: () => void
}

const fx = vi.hoisted(() => ({
  engine: {
    recording: false, transcribing: false, transport: null as 'stream' | 'batch' | null,
    streamEnabled: true, error: null as string | null, sessionOwner: 'slot-a' as string | null,
    follows: false,
    toggle: () => {}, start: async (_opts?: unknown) => {}, stop: () => {}, cancel: () => {}, prewarm: () => {},
    cut: (): boolean => true, releaseReports: () => {},
    level: 0, deviceLabel: '', deviceId: '', clearError: () => {}, partial: '',
    download: null, sampleRef: { current: {} }, switchDevice: () => {}, deviceSwitchIsLive: false,
    keptRecording: null, drainCancellable: false,
    muted: false, setMuted: (_m: boolean): boolean => true,
  },
  opts: null as unknown,
  stopSpeaking: vi.fn(),
}))

vi.mock('../../hooks/useVoiceInput', () => ({
  useVoiceInput: (_onText: unknown, opts: unknown) => {
    fx.opts = opts
    return fx.engine
  },
  voiceInputSupported: true,
}))
vi.mock('../../hooks/usePushToTalk', () => ({ usePushToTalk: () => ({ config: { enabled: false, mode: 'hybrid', binding: { code: 'AltRight' }, holdMs: 500 }, phase: 'idle', holding: false }) }))
vi.mock('../../hooks/voiceTranscriptInbox', () => ({ redeliverPending: () => {}, deliveringHeld: () => false }))
vi.mock('../../lib/haptic', () => ({ haptic: () => {} }))
vi.mock('../chat/speakReply', () => ({ stopSpeaking: () => fx.stopSpeaking() }))

import { api } from '../../api/client'
import { _resetMicOwner, useComposerVoice } from '../../chat-core/composer/useComposerVoice'
import { _resetSpoken } from '../../lib/spokenLines'
import { createTestStore } from '../../test/helpers'
import { useHandsFreeSession } from './useHandsFreeSession'

const deliver = vi.fn()
let addressed: ReturnType<typeof vi.spyOn>

async function mount() {
  const e = fx.engine
  Object.assign(e, { recording: false, transcribing: false, transport: null, error: null, partial: '', level: 0, streamEnabled: true, sessionOwner: 'slot-a' })
  e.start = vi.fn(async () => { e.recording = true; e.transport = 'stream' })
  e.cancel = vi.fn(() => { e.recording = false; e.transcribing = false; e.transport = null })
  e.cut = vi.fn(() => e.transport === 'stream' && e.recording)
  const field = { current: '' }
  const endpoint = { current: (_nextBegan?: boolean) => {} }
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  qc.setQueryData(['sttConfig'], { enabled: true, available: true, provider: 'local', streaming: true, submit_on_release: false, polish: false })
  const store = createTestStore()
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}><Provider store={store}>{children}</Provider></QueryClientProvider>
  )
  const view = renderHook(() => {
    // The panel's wiring: the field's setter is the host's, and the voice's
    // endpoint is the session's while one is open.
    const voice = useComposerVoice({ sessionId: 'slot-a', inputRef: field, setInput: v => { field.current = v }, onAutoSubmit: n => endpoint.current(n) })
    const session = useHandsFreeSession({ voice, textRef: field, setText: v => { field.current = v }, deliver, lastLine: () => '', available: true, onLost: () => {} })
    endpoint.current = n => session.onEndpoint(n === true)
    return { voice, session }
  }, { wrapper })
  // The engine's state is a plain object: a render reads what the test set,
  // and a start that render makes settles inside the awaited act.
  const settle = async () => {
    view.rerender()
    await act(async () => { await Promise.resolve() })
  }
  const opts = () => fx.opts as Opts
  return {
    field,
    session: () => view.result.current.session,
    async open() {
      act(() => { view.result.current.session.openSession() })
      await settle()
    },
    /** The recognizer's words so far in this utterance: *parts*, the first
     *  *finals* of them finished. */
    async hear(parts: string[], finals = 0) {
      e.partial = parts.join(' ')
      act(() => { opts().onPartial?.(e.partial, 'slot-a', { parts, finals }) })
      await settle()
    },
    async endpoint() {
      act(() => { opts().onEndpoint?.(false) })
      await settle()
    },
    /** The capture ends on its own, with no error. */
    async captureEnds() {
      act(() => { opts().onCaptureStop?.() })
      e.recording = false
      e.transport = null
      e.partial = ''
      await settle()
    },
    /** The person types *value* into the panel's field, as its `onChange` does. */
    async type(value: string) {
      field.current = value
      act(() => { view.result.current.voice.noteComposerValue(value) })
      await settle()
    },
    async stopListening() {
      act(() => { view.result.current.session.close() })
      await settle()
    },
  }
}

/** Open a session on an empty field, hear a partial, Stop listening, type
 *  `Open` and listen again: the cancel left dictation's caret at 0, ahead of
 *  the typed word. */
async function listenAgainAfterTyping() {
  const t = await mount()
  await t.open()
  await t.hear(['Hel'])
  expect(t.field.current).toBe('Hel')
  await t.stopListening()
  expect(t.field.current).toBe('')
  await t.type('Open')
  await t.open()
  return t
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
  _resetMicOwner()
  _resetSpoken()
  deliver.mockReset()
  addressed = vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('hands-free session: the words it judges are the transcript the voice wrote', () => {
  it('an utterance written ahead of the typed word is judged and kept as said, and the field goes back to the typed word', async () => {
    const t = await listenAgainAfterTyping()
    await t.hear(['Open Calendar'])
    expect(t.field.current).toBe('Open Calendar Open')
    await t.endpoint()
    expect(t.field.current).toBe('Open')
    expect(addressed).toHaveBeenCalledTimes(1)
    expect(addressed.mock.calls[0][0]).toBe('Open Calendar')
    expect(t.session().heard).toBe('Open Calendar')
    expect(deliver).not.toHaveBeenCalled()
  })

  it('an utterance written inside the field, ahead of typed words that start the same, is judged as said', async () => {
    const t = await mount()
    await t.type('Hi')
    await t.open()
    await t.hear(['foo'])
    expect(t.field.current).toBe('Hi foo')
    await t.stopListening()
    expect(t.field.current).toBe('Hi')
    await t.type('Hi there')
    await t.open()
    await t.hear(['the plan'])
    expect(t.field.current).toBe('Hi the plan there')
    await t.endpoint()
    expect(t.field.current).toBe('Hi there')
    expect(addressed.mock.calls[0][0]).toBe('the plan')
    expect(t.session().heard).toBe('the plan')
  })

  it('an utterance in two segments is judged whole, in the order it was said', async () => {
    const t = await listenAgainAfterTyping()
    await t.hear(['Open Calendar'], 1)
    await t.hear(['Open Calendar', 'and Mail'], 1)
    expect(t.field.current).toBe('Open Calendar and Mail Open')
    await t.endpoint()
    expect(t.field.current).toBe('Open')
    expect(addressed.mock.calls[0][0]).toBe('Open Calendar and Mail')
    expect(t.session().heard).toBe('Open Calendar and Mail')
  })

  it('a capture that ends on its own keeps the cut-off words as said for a press', async () => {
    const t = await listenAgainAfterTyping()
    await t.hear(['Open Calendar'])
    expect(t.field.current).toBe('Open Calendar Open')
    await t.captureEnds()
    expect(t.field.current).toBe('Open')
    expect(t.session().heard).toBe('Open Calendar')
    expect(addressed).not.toHaveBeenCalled()
  })
})
