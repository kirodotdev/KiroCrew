/**
 * A duplex stream (the desktop agent's hands-free session) follows its composer
 * to a new chat: the panel's field is one field whichever chat it asks, so the
 * chat its first ask makes, with no chat yet or after New chat, takes the running
 * stream over instead of ending it. An ordinary dictation still ends when its
 * chat changes.
 *
 * Real `useComposerVoice` and `useVoiceInput`; the socket is a stub whose
 * callbacks the test drives.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render } from '@testing-library/react'
import { useReducer, useRef } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { TranscriptParts } from '../../lib/dictationText'

interface StreamOpts {
  onPartial: (text: string, parts: TranscriptParts, closed?: boolean) => void
  onFinal: (text: string, parts: TranscriptParts) => void
  onCaptureStop?: () => void
}
const ctl: {
  /** The callbacks of the composer whose stream started. */
  live: { current: StreamOpts } | null
  stop: ReturnType<typeof vi.fn>
  /** Holds the next start open until it is called. */
  hold: boolean
  open: (() => void) | null
} = { live: null, stop: vi.fn(), hold: false, open: null }

vi.mock('../../hooks/useStreamingStt', async () => {
  const { useRef: useR, useState } = await import('react')
  return {
    streamingSupported: true,
    useStreamingStt: (opts: StreamOpts) => {
      const [s, set] = useState({ recording: false, draining: false })
      const live = useR(opts)
      live.current = opts
      return {
        ...s, muted: false, setMuted: () => false, switchDevice: vi.fn(), cancel: vi.fn(), cut: () => true,
        start: async () => {
          ctl.live = live
          if (ctl.hold) await new Promise<void>(resolve => { ctl.open = resolve })
          set({ recording: true, draining: false })
          return true
        },
        stop: () => { ctl.stop(); opts.onCaptureStop?.(); set({ recording: false, draining: true }) },
      }
    },
  }
})
vi.mock('../../hooks/usePushToTalk', () => ({ usePushToTalk: () => ({ config: { enabled: false, mode: 'hybrid', binding: { code: 'AltRight' }, holdMs: 500 }, phase: 'idle', holding: false }) }))
const STT = { enabled: true, available: true, streaming: true, provider: 'local' }
vi.mock('../../api/client', () => ({ api: { sttConfig: vi.fn().mockResolvedValue({ enabled: true, available: true, streaming: true, provider: 'local' }) } }))

import { useComposerVoice, _resetMicOwner } from './useComposerVoice'

let field = ''
const seen: { voice: ReturnType<typeof useComposerVoice> | null; other: ReturnType<typeof useComposerVoice> | null } = { voice: null, other: null }

/** Stands in for the desktop agent panel: one field, whichever chat it asks. */
function Panel({ sessionId }: { sessionId: string | null }) {
  const [, rerender] = useReducer((n: number) => n + 1, 0)
  const inputRef = useRef('')
  inputRef.current = field
  seen.voice = useComposerVoice({
    sessionId,
    inputRef,
    setInput: v => { field = v; inputRef.current = v; rerender() },
  })
  return null
}

/** Another composer, in a chat of its own. */
function Other() {
  const inputRef = useRef('')
  seen.other = useComposerVoice({ sessionId: 'x', inputRef, setInput: () => {} })
  return null
}

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
qc.setQueryData(['sttConfig'], STT)
const panel = (sessionId: string | null) => <QueryClientProvider client={qc}><Other /><Panel sessionId={sessionId} /></QueryClientProvider>

const partial = (text: string) => ctl.live!.current.onPartial(text, { parts: [text], finals: 0 })

/** Open a capture in *from*, hear "Open", then the first ask makes chat `b`. */
async function listenThenMakeChat(from: string | null, duplex: boolean) {
  const view = render(panel(from))
  await act(async () => {})
  // The socket reports recording in the same commit that takes the microphone.
  let started: Promise<void> | void
  act(() => { started = seen.voice!.startVoice(duplex ? { duplex: true } : undefined) })
  await act(async () => { await started })
  await act(async () => { partial('Open') })
  expect(field).toBe('Open')
  view.rerender(panel('b'))
  await act(async () => {})
  return view
}

beforeEach(() => {
  field = ''
  ctl.stop = vi.fn()
  ctl.hold = false
  ctl.open = null
  ctl.live = null
  _resetMicOwner()
})

describe('a duplex stream when its composer moves to a new chat', () => {
  it.each([
    ['the first ask makes a chat', null],
    ['the first ask after New chat makes a chat', 'a'],
  ])('keeps recording, owned by the new chat, when %s', async (_name, from) => {
    await listenThenMakeChat(from, true)
    expect(ctl.stop).not.toHaveBeenCalled()
    expect(seen.voice!.voice.recording).toBe(true)
    expect(seen.voice!.voiceOwned).toBe(true)
    // Another composer finds the microphone busy in the new chat.
    expect(seen.other!.micBusyElsewhereSession).toBe('b')
    // Words heard after the switch land in the same field.
    await act(async () => { partial('Open the second one') })
    expect(field).toBe('Open the second one')
    await act(async () => { ctl.live!.current.onFinal('Open the second one.', { parts: ['Open the second one.'], finals: 1 }) })
    expect(field).toBe('Open the second one.')
  })

  it('records for the new chat when the chat is made while its start is still in flight', async () => {
    const view = render(panel('a'))
    await act(async () => {})
    ctl.hold = true
    let started: Promise<void> | void
    act(() => { started = seen.voice!.startVoice({ duplex: true }) })
    view.rerender(panel('b'))
    await act(async () => {})
    await act(async () => { ctl.open!(); await started })
    expect(ctl.stop).not.toHaveBeenCalled()
    expect(seen.voice!.voice.recording).toBe(true)
    expect(seen.voice!.voiceOwned).toBe(true)
    await act(async () => { partial('Open') })
    expect(field).toBe('Open')
  })
})

describe('an ordinary dictation when its chat changes', () => {
  it('stops', async () => {
    await listenThenMakeChat('a', false)
    expect(ctl.stop).toHaveBeenCalledTimes(1)
    expect(seen.voice!.voice.recording).toBe(false)
  })

  it('is stopped when the chat changes while its start is still in flight', async () => {
    const view = render(panel('a'))
    await act(async () => {})
    ctl.hold = true
    let started: Promise<void> | void
    act(() => { started = seen.voice!.startVoice() })
    view.rerender(panel('b'))
    await act(async () => {})
    await act(async () => { ctl.open!(); await started })
    expect(ctl.stop).toHaveBeenCalledTimes(1)
    expect(seen.voice!.voiceOwned && seen.voice!.voice.recording).toBe(false)
  })
})
