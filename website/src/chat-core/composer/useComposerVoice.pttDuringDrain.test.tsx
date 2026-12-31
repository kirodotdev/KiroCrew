/**
 * A push-to-talk press made while an earlier dictation is still being
 * transcribed opens no capture of its own (`startVoice` refuses it). When that
 * press turns out to be a shortcut (⌥← jumps a word with the same right Option
 * the key is bound to), it has nothing of its own to discard, so the earlier
 * transcription keeps running and its words still land.
 *
 * Real `useComposerVoice`, `useVoiceInput` and `usePushToTalk`; the socket is a
 * stub whose callbacks the test drives and whose cancels it counts.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render } from '@testing-library/react'
import { useReducer, useRef } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { TranscriptParts } from '../../lib/dictationText'
import { savePttConfig } from '../../lib/pushToTalk'

// The real engine arms the key only where the browser can record, and reads
// that once at import: give happy-dom a microphone and a recorder first.
vi.hoisted(() => {
  Object.defineProperty(navigator, 'mediaDevices', {
    value: { getUserMedia: () => new Promise(() => {}), enumerateDevices: () => Promise.resolve([]) },
    configurable: true,
  })
  Object.defineProperty(globalThis, 'MediaRecorder', {
    value: class { static isTypeSupported() { return true } },
    configurable: true,
    writable: true,
  })
})

interface StreamOpts {
  onPartial: (text: string, parts: TranscriptParts, closed?: boolean) => void
  onFinal: (text: string, parts: TranscriptParts) => void
  onCaptureStop?: () => void
}
type StreamState = { recording: boolean; draining: boolean }
const ctl: { opts: StreamOpts | null; set: ((s: StreamState) => void) | null; cancels: number } = { opts: null, set: null, cancels: 0 }

vi.mock('../../hooks/useStreamingStt', async () => {
  const { useState } = await import('react')
  return {
    streamingSupported: true,
    useStreamingStt: (opts: StreamOpts) => {
      const [s, set] = useState<StreamState>({ recording: false, draining: false })
      ctl.opts = opts
      ctl.set = set
      return {
        ...s, muted: false, setMuted: () => false, switchDevice: vi.fn(),
        cancel: () => { ctl.cancels++; set({ recording: false, draining: false }) },
        start: async () => { set({ recording: true, draining: false }); return true },
        stop: () => { opts.onCaptureStop?.(); set({ recording: false, draining: true }) },
      }
    },
  }
})
const STT = { enabled: true, available: true, streaming: true, provider: 'local' }
vi.mock('../../api/client', () => ({ api: { sttConfig: vi.fn().mockResolvedValue({ enabled: true, available: true, streaming: true, provider: 'local' }) } }))

import { useComposerVoice, _resetMicOwner } from './useComposerVoice'

let draft = ''
const seen: { voice: ReturnType<typeof useComposerVoice> | null } = { voice: null }

function Page() {
  const [, rerender] = useReducer((n: number) => n + 1, 0)
  const inputRef = useRef('')
  inputRef.current = draft
  seen.voice = useComposerVoice({
    sessionId: 'a',
    inputRef,
    setInput: v => { draft = v; inputRef.current = v; rerender() },
    isComposerFor: t => t === 'a',
    pushToTalk: true,
  })
  return null
}

const FINAL = 'Please list the newest files.'
const FINAL_PARTS: TranscriptParts = { parts: ['Please list the newest files.'], finals: 1 }

function key(type: 'keydown' | 'keyup', code: string, altKey = true) {
  document.dispatchEvent(new KeyboardEvent(type, { code, altKey, bubbles: true, cancelable: true }))
}

/** Dictate "Please" from the mic button and stop: its transcription is now in flight. */
async function dictateAndStop() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  qc.setQueryData(['sttConfig'], STT)
  render(<QueryClientProvider client={qc}><Page /></QueryClientProvider>)
  await act(async () => {})
  await act(async () => { await seen.voice!.startVoice() })
  await act(async () => { ctl.opts!.onPartial('Please', { parts: ['Please'], finals: 0 }) })
  expect(draft).toBe('Please')
  await act(async () => { seen.voice!.stopVoice() })
  expect(seen.voice!.voice.transcribing).toBe(true)
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  localStorage.clear()
  savePttConfig({ enabled: true, mode: 'hybrid', binding: { code: 'AltRight' }, holdMs: 500, pointerHold: false, pointerHoldMs: 500 })
  _resetMicOwner()
  draft = ''
  ctl.cancels = 0
})
afterEach(() => {
  localStorage.clear()
  vi.useRealTimers()
})

describe('a push-to-talk press made while an earlier dictation is transcribing', () => {
  it('leaves that transcription running when the press is a word jump, and its words land', async () => {
    await dictateAndStop()
    await act(async () => { key('keydown', 'AltRight') })
    await act(async () => { key('keydown', 'ArrowLeft'); key('keyup', 'ArrowLeft'); key('keyup', 'AltRight', false) })
    expect(ctl.cancels).toBe(0)
    expect(seen.voice!.voice.transcribing).toBe(true)
    await act(async () => { ctl.opts!.onFinal(FINAL, FINAL_PARTS) })
    expect(draft).toBe(FINAL)
  })

  it('still ends it when the key is held past the cutoff, as before', async () => {
    await dictateAndStop()
    await act(async () => { key('keydown', 'AltRight') })
    await act(async () => { vi.advanceTimersByTime(500) })
    await act(async () => { key('keyup', 'AltRight', false) })
    expect(ctl.cancels).toBe(1)
  })
})

describe('a push-to-talk press that is a word jump with nothing transcribing', () => {
  it('discards the capture it opened', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    qc.setQueryData(['sttConfig'], STT)
    render(<QueryClientProvider client={qc}><Page /></QueryClientProvider>)
    await act(async () => {})
    await act(async () => { key('keydown', 'AltRight') })
    expect(seen.voice!.voice.recording).toBe(true)
    await act(async () => { key('keydown', 'ArrowLeft'); key('keyup', 'ArrowLeft'); key('keyup', 'AltRight', false) })
    expect(ctl.cancels).toBe(1)
    expect(seen.voice!.voice.recording).toBe(false)
  })
})
