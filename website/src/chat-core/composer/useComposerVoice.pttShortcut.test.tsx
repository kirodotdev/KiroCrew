/**
 * A push-to-talk key press opens capture on its keydown, before anyone knows
 * whether it is dictation or a shortcut (on macOS, ⌥← jumps a word with the
 * same right Option the key is bound to). When that capture fails while the
 * press is still undecided, the failure waits: a shortcut drops it, and a hold
 * or a tap that latches dictation on reports it, error and sound alike.
 *
 * Real `useComposerVoice`, `useVoiceInput` and `usePushToTalk`; the socket is a
 * stub whose fatal frame the test sends, announced the way the real hook does.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { DICTATION_STOPPED_KIND, MC_NOTIFICATION_EVENT, dispatchMcNotification } from '../../hooks/notificationEvent'
import { savePttConfig } from '../../lib/pushToTalk'

// The real engine arms the key only where the browser can record, and reads
// that once at import: give happy-dom a microphone and a recorder first. The
// stream stub opens the microphone itself, so nothing here ever answers.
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
  onError?: (msg: string) => void
  onStopped?: () => void
}
type StreamState = { recording: boolean; draining: boolean }
const ctl: { opts: StreamOpts | null; set: ((s: StreamState) => void) | null } = { opts: null, set: null }

vi.mock('../../hooks/useStreamingStt', async () => {
  const { useState } = await import('react')
  return {
    streamingSupported: true,
    useStreamingStt: (opts: StreamOpts) => {
      const [s, set] = useState<StreamState>({ recording: false, draining: false })
      ctl.opts = opts
      ctl.set = set
      return {
        ...s, muted: false, setMuted: () => false, switchDevice: vi.fn(), stop: vi.fn(),
        cancel: () => set({ recording: false, draining: false }),
        start: async () => { set({ recording: true, draining: false }); return true },
      }
    },
  }
})
const STT = { enabled: true, available: true, streaming: true, provider: 'local' }
vi.mock('../../api/client', () => ({ api: { sttConfig: vi.fn().mockResolvedValue({ enabled: true, available: true, streaming: true, provider: 'local' }) } }))

import { useComposerVoice, composerVoiceInputProps, _resetMicOwner } from './useComposerVoice'

const MISSING = 'The speech model is not ready yet.'

/** The real hook's fatal frame: announce the stop (the caller's way, else the sound), report it, end capture. */
function fatalFrame(message: string) {
  const opts = ctl.opts!
  if (opts.onStopped) opts.onStopped()
  else dispatchMcNotification(DICTATION_STOPPED_KIND)
  opts.onError?.(message)
  ctl.set!({ recording: false, draining: false })
}

function key(type: 'keydown' | 'keyup', code: string, altKey = true) {
  document.dispatchEvent(new KeyboardEvent(type, { code, altKey, bubbles: true, cancelable: true }))
}

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  qc.setQueryData(['sttConfig'], STT)
  const inputRef = { current: '' }
  return renderHook(
    () => useComposerVoice({ sessionId: 'slot-a', inputRef, setInput: () => {}, pushToTalk: true }),
    { wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider> },
  )
}

/** Right Option goes down, its capture starts, and then fails before the press is decided. */
async function pressThatFails(hook: ReturnType<typeof mount>) {
  await act(async () => { key('keydown', 'AltRight') })
  await act(async () => { fatalFrame(MISSING) })
  return () => composerVoiceInputProps(hook.result.current).voiceError
}

const sounds: string[] = []
const onSound = (e: Event) => { sounds.push(String((e as CustomEvent<{ kind?: string }>).detail?.kind)) }

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  localStorage.clear()
  savePttConfig({ enabled: true, mode: 'hybrid', binding: { code: 'AltRight' }, holdMs: 500, pointerHold: false, pointerHoldMs: 500 })
  _resetMicOwner()
  sounds.length = 0
  window.addEventListener(MC_NOTIFICATION_EVENT, onSound)
})
afterEach(() => {
  window.removeEventListener(MC_NOTIFICATION_EVENT, onSound)
  localStorage.clear()
  vi.useRealTimers()
})

describe('a push-to-talk press whose capture fails before the press is decided', () => {
  it('reports nothing when the press turns out to be a word jump', async () => {
    const hook = mount()
    const shown = await pressThatFails(hook)
    expect(shown()).toBeNull()
    await act(async () => { key('keydown', 'ArrowLeft'); key('keyup', 'ArrowLeft'); key('keyup', 'AltRight', false) })
    expect(shown()).toBeNull()
    expect(sounds).toEqual([])
  })

  it('reports the failure once the key is held past the cutoff', async () => {
    const hook = mount()
    const shown = await pressThatFails(hook)
    await act(async () => { vi.advanceTimersByTime(500) })
    expect(shown()).toBe(MISSING)
    expect(sounds).toEqual(['dictation'])
    await act(async () => { key('keyup', 'AltRight', false) })
    expect(shown()).toBe(MISSING)
  })

  it('reports the failure when a tap latches dictation on', async () => {
    const hook = mount()
    const shown = await pressThatFails(hook)
    await act(async () => { vi.advanceTimersByTime(120); key('keyup', 'AltRight', false) })
    expect(shown()).toBe(MISSING)
    expect(sounds).toEqual(['dictation'])
  })

  it('leaves an earlier dictation\'s error alone when the press could not start', async () => {
    const hook = mount()
    // A dictation from the mic button is still being transcribed, then fails.
    await act(async () => { await hook.result.current.startVoice() })
    await act(async () => { ctl.set!({ recording: false, draining: true }) })
    await act(async () => { ctl.opts!.onError?.('lost') })
    const shown = () => composerVoiceInputProps(hook.result.current).voiceError
    expect(shown()).toBe('lost')
    // The key cannot start while that transcription is in flight, so its
    // shortcut has nothing of its own to drop.
    await act(async () => { key('keydown', 'AltRight'); key('keydown', 'ArrowLeft'); key('keyup', 'AltRight', false) })
    expect(shown()).toBe('lost')
  })
})
