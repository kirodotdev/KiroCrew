/**
 * The fake voice input, the field and the helpers that the hands-free session's
 * own tests share (`useHandsFreeSession.test.tsx`,
 * `useHandsFreeSession.decisions.test.tsx`). Each imports this module first,
 * ahead of the session: vitest hoists the vi.mock factory below, so it is
 * registered before the module it stubs loads. A case fakes its own clock
 * and restores it in its own `afterEach`, around `resetHandsFreeSessionCase`
 * and `endHandsFreeSessionCase`.
 */
import { vi } from 'vitest'
import { act } from '@testing-library/react'
import { useState } from 'react'

const fx = vi.hoisted(() => ({ stopSpeaking: vi.fn() }))
vi.mock('../pages/chat/speakReply', () => ({ stopSpeaking: () => fx.stopSpeaking() }))

import { api } from '../api/client'
import type { ComposerVoice, DictationWriteRun } from '../chat-core/composer/useComposerVoice'
import { setVoicePlaying } from '../store/chatSlice'
import { createTestStore, renderHookWithProviders } from './helpers'
import { _resetSpoken, noteAudible, noteReplyComplete, noteSpoken, noteVoiceIdle } from '../lib/spokenLines'
import { BARGE_IN_LEVEL } from '../pages/desktop-agent/handsFree'
import { useHandsFreeSession } from '../pages/desktop-agent/useHandsFreeSession'

export { fx }

/** The fake voice input's controls, set by the hook below each render. */
export let voice: {
  setRecording: (v: boolean) => void
  setTranscribing: (v: boolean) => void
  setLevel: (v: number) => void
  setPartial: (v: string) => void
  setError: (v: string | null) => void
  setEdited: (v: boolean) => void
  setStreaming: (v: boolean) => void
  /** The speech model is still loading. */
  setLoading: (v: boolean) => void
  /** The panel's send ending the capture, as `disarmForSend` does. */
  send: () => void
}
/** The field as the panel holds it. A test's assignment to `current` is the
 *  voice writing it at the field's end, which the voice records as its run of
 *  writes (`lastWrite`) with the recognizer's words, what follows the run's
 *  start; `write` is the voice writing *words* anywhere else in it. `others`
 *  is anyone else writing it (a send, Clear, typing), as the session's own
 *  writes are. Where the real composer writes ahead of typed words is
 *  `useHandsFreeSession.words.test.tsx`'s. */
export interface FakeField {
  current: string
  write: (value: string, words: string) => void
  others: (value: string) => void
  run: DictationWriteRun | null
}
export let field: FakeField

function fakeField(): FakeField {
  let value = ''
  const f: FakeField = {
    get current() { return value },
    set current(next: string) {
      const run = f.run
      const from = run === null ? value : run.value === value ? run.from : null
      if (from !== null && !next.startsWith(from)) throw new Error(`the voice writes '${next}' inside '${from}': say its words with field.write`)
      f.write(next, from === null ? '' : next.slice(from.length))
    },
    write(next: string, words: string) {
      const run = f.run
      f.run = { value: next, from: run === null ? value : run.value === value ? run.from : null, words: words.trim() }
      value = next
    },
    others(next: string) { value = next },
    run: null,
  }
  return f
}
/** The fake voice's error as the panel would show it. */
export let shownError: string | null = null
export const startVoice = vi.fn()
export const stopVoice = vi.fn()
export const disarmForSend = vi.fn()
export const cancelVoice = vi.fn()
export const cutUtterance = vi.fn()
export const deliver = vi.fn()
export const onLost = vi.fn()
/** What the fake's next start does (`startOutcome`): record, refuse at once,
 *  settle unrecorded, settle unrecorded with an error (as the engine does for a
 *  microphone that opened with no audio track), reject, or wait for
 *  `settleStart`, which records only while the start's `wanted` still says so,
 *  as the engine asks it after each wait. `canCut`: whether the fake's capture
 *  is a stream that can be cut between utterances. */
export const fake = {
  startOutcome: 'record' as 'record' | 'refuse' | 'fail' | 'error' | 'reject' | 'defer',
  canCut: true,
}
/** The error the fake's start reports when it fails with one. */
export const START_ERROR = 'Could not start the microphone.'
export let settleStart: () => void = () => {}
/** Rejects the start `defer` holds, as a start that throws does. */
export let rejectStart: () => void = () => {}

function useFakeVoice(): ComposerVoice {
  const [recording, setRecording] = useState(false)
  const [transcribing, setTranscribing] = useState(false)
  const [level, setLevel] = useState(0)
  const [partial, setPartial] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [edited, setEdited] = useState(false)
  const [streaming, setStreaming] = useState(true)
  const [loading, setLoading] = useState(false)
  const send = () => { disarmForSend(); field.run = null; setRecording(false) }
  voice = { setRecording, setTranscribing, setLevel, setPartial, setError, setEdited, setStreaming, setLoading, send }
  shownError = error
  return {
    voice: { recording, transcribing, level, partial, error, streamEnabled: streaming, download: loading ? { done: 0, total: 0, stage: 'preparing' } : null },
    voiceOwned: true,
    editedDuringCapture: edited,
    lastWrite: () => field.run,
    startVoice: (opts?: unknown) => {
      startVoice(opts)
      if (fake.startOutcome === 'refuse') return undefined
      field.run = null
      // A start clears the last error, as `useVoiceInput.start` does.
      setError(null)
      if (fake.startOutcome === 'defer') {
        return new Promise<void>((resolve, reject) => {
          settleStart = () => {
            if ((opts as { wanted?: () => boolean } | undefined)?.wanted?.() !== false) setRecording(true)
            resolve()
          }
          rejectStart = () => reject(new DOMException('MediaStream has no audio track', 'InvalidStateError'))
        })
      }
      if (fake.startOutcome === 'record') setRecording(true)
      if (fake.startOutcome === 'error') setError(START_ERROR)
      if (fake.startOutcome === 'reject') return Promise.reject(new DOMException('MediaStream has no audio track', 'InvalidStateError'))
      return Promise.resolve()
    },
    stopVoice: (intent?: unknown) => { stopVoice(intent); setRecording(false) },
    cancelVoice: () => { cancelVoice(); setRecording(false) },
    disarmForSend: send,
    cutUtterance: () => {
      cutUtterance()
      if (!fake.canCut || !recording) return false
      field.run = null
      return true
    },
  } as unknown as ComposerVoice
}

export function mount(available = { current: true }) {
  const store = createTestStore()
  const textRef = fakeField()
  field = textRef
  const view = renderHookWithProviders(() => {
    const v = useFakeVoice()
    return useHandsFreeSession({
      voice: v,
      textRef,
      setText: value => { textRef.others(value) },
      deliver,
      lastLine: () => 'Written last line',
      available: available.current,
      onLost,
    })
  }, { store })
  return { ...view, store }
}

export const flush = () => act(async () => { await Promise.resolve() })

/** One utterance: its sound, its partial, the words the capture wrote, then
 *  its end. */
export async function say(view: ReturnType<typeof mount>, words: string) {
  act(() => voice.setLevel(BARGE_IN_LEVEL))
  act(() => voice.setPartial(words))
  field.current += words
  act(() => view.result.current.onEndpoint())
  // The stream is cut and goes on; the next utterance starts with no partial.
  act(() => voice.setPartial(''))
  act(() => voice.setLevel(0))
  await flush()
}

/** A whole reply read aloud to its end, with *lines* as its sentences. */
export function replyPlayed(view: ReturnType<typeof mount>, ...lines: string[]) {
  for (const line of lines) noteSpoken(line)
  noteReplyComplete()
  act(() => { view.store.dispatch(setVoicePlaying(true)) })
  for (const line of lines) noteAudible(line)
  stopsPlaying(view)
  act(() => noteVoiceIdle())
}

/** The voice starts reading *line*, handed to synthesis earlier, aloud. */
export const startsPlaying = (view: ReturnType<typeof mount>, line: string) => { noteAudible(line); act(() => { view.store.dispatch(setVoicePlaying(true)) }) }
/** The voice stops: nothing plays. */
export const stopsPlaying = (view: ReturnType<typeof mount>) => { noteAudible(null); act(() => { view.store.dispatch(setVoicePlaying(false)) }) }

export async function openSession(view: ReturnType<typeof mount>) {
  act(() => view.result.current.openSession())
  await flush()
}

/** The addressee check, answering none unless a case says otherwise. */
export let addressed: ReturnType<typeof vi.spyOn>

export function resetHandsFreeSessionCase() {
  fake.startOutcome = 'record'
  fake.canCut = true
  _resetSpoken()
  fx.stopSpeaking.mockReset()
  startVoice.mockReset()
  stopVoice.mockReset()
  disarmForSend.mockReset()
  cancelVoice.mockReset()
  cutUtterance.mockReset()
  deliver.mockReset()
  onLost.mockReset()
  addressed = vi.spyOn(api, 'desktopAgentAddressed').mockResolvedValue('none')
}

export function endHandsFreeSessionCase() {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
}
