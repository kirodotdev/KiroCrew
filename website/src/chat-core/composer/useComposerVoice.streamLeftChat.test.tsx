/**
 * A streaming dictation whose chat is left before its final transcript arrives:
 * the whole transcript lands in that chat's draft, in place of the live words
 * the draft already kept, whether the user opened another chat (the composer
 * stays mounted) or another page (the composer unmounts mid-drain).
 *
 * Real `useComposerVoice`, `useVoiceInput` and inbox; the socket is a stub
 * whose callbacks the test drives.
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
  onError?: (msg: string) => void
  keepDrainOnUnmount?: () => boolean
}
const ctl: { opts: StreamOpts | null; set: ((s: { recording: boolean; draining: boolean }) => void) | null; kept: boolean } = { opts: null, set: null, kept: false }

vi.mock('../../hooks/useStreamingStt', async () => {
  const { useEffect: useEff, useRef: useR, useState } = await import('react')
  return {
    streamingSupported: true,
    useStreamingStt: (opts: StreamOpts) => {
      const [s, set] = useState({ recording: false, draining: false })
      const live = useR({ opts, s })
      live.current = { opts, s }
      ctl.opts = opts
      ctl.set = set
      // Mirrors the real hook: a drain still in flight at unmount is offered to the caller.
      useEff(() => () => {
        if (live.current.s.draining) ctl.kept = live.current.opts.keepDrainOnUnmount?.() ?? false
      }, [])
      return {
        ...s, muted: false, setMuted: () => false, switchDevice: vi.fn(), cancel: vi.fn(),
        start: async () => { set({ recording: true, draining: false }); return true },
        stop: () => { opts.onCaptureStop?.(); set({ recording: false, draining: true }) },
      }
    },
  }
})
vi.mock('../../hooks/usePushToTalk', () => ({ usePushToTalk: () => ({ config: { enabled: false, mode: 'hybrid', binding: { code: 'AltRight' }, holdMs: 500 }, phase: 'idle', holding: false }) }))
const STT = { enabled: true, available: true, streaming: true, provider: 'local' }
vi.mock('../../api/client', () => ({ api: { sttConfig: vi.fn().mockResolvedValue({ enabled: true, available: true, streaming: true, provider: 'local' }) } }))

import { useComposerVoice, _resetMicOwner } from './useComposerVoice'
import { _heldCount } from '../../hooks/voiceTranscriptInbox'

let drafts: Record<string, string> = {}
const seen: { voice: ReturnType<typeof useComposerVoice> | null } = { voice: null }

/** Stands in for ChatPage: one composer over many chats, each chat's draft kept on a switch. */
function Page({ sessionId }: { sessionId: string }) {
  const [, rerender] = useReducer((n: number) => n + 1, 0)
  const inputRef = useRef('')
  inputRef.current = drafts[sessionId] ?? ''
  const sessionRef = useRef(sessionId)
  sessionRef.current = sessionId
  seen.voice = useComposerVoice({
    sessionId,
    inputRef,
    setInput: v => { drafts[sessionRef.current] = v; inputRef.current = v; rerender() },
    isComposerFor: t => t === sessionRef.current,
    deliverOffScreen: (target, append) => { drafts[target] = append(drafts[target] ?? ''); rerender() },
  })
  return null
}

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
qc.setQueryData(['sttConfig'], STT)
const page = (sessionId: string) => <QueryClientProvider client={qc}><Page sessionId={sessionId} /></QueryClientProvider>

const FINAL = 'Please list the three newest files in my project folder. Then read them.'
const FINAL_PARTS: TranscriptParts = { parts: ['Please list the three newest files in my project folder.', 'Then read them.'], finals: 2 }

/** A draft typed before the dictation that holds the same word, the caret at its start. */
const TYPED = 'Please call Bob'

/**
 * Dictate into chat `a` until the live words read "Please", then press Stop.
 * With `beforeTyped`, the words go in front of the draft `TYPED`.
 */
async function dictateAndStop(beforeTyped = false): Promise<ReturnType<typeof render>> {
  if (beforeTyped) drafts.a = TYPED
  const view = render(page('a'))
  await act(async () => {})
  if (beforeTyped) seen.voice!.voiceCaretRef.current = { start: 0, end: 0 }
  await act(async () => { await seen.voice!.startVoice() })
  await act(async () => { ctl.opts!.onPartial('Please', { parts: ['Please'], finals: 0 }) })
  expect(drafts.a).toBe(beforeTyped ? `Please ${TYPED}` : 'Please')
  await act(async () => { ctl.opts!.onCaptureStop?.(); ctl.set!({ recording: false, draining: true }) })
  return view
}

beforeEach(() => {
  drafts = {}
  ctl.kept = false
  _resetMicOwner()
})

describe('a streaming transcript whose chat was left before it finished', () => {
  it('lands whole in the chat it was dictated in when another chat is open', async () => {
    const view = await dictateAndStop()
    view.rerender(page('b'))
    await act(async () => {})
    await act(async () => { ctl.opts!.onFinal(FINAL, FINAL_PARTS) })
    expect(drafts.a).toBe(FINAL)
    expect(drafts.b ?? '').toBe('')
  })

  it('replaces only the dictated words, not the same word typed in the draft, when another chat is open', async () => {
    const view = await dictateAndStop(true)
    view.rerender(page('b'))
    await act(async () => {})
    await act(async () => { ctl.opts!.onFinal(FINAL, FINAL_PARTS) })
    expect(drafts.a).toBe(`${FINAL} ${TYPED}`)
  })

  it('replaces only the dictated words, not the same word typed in the draft, when the page was left', async () => {
    const view = await dictateAndStop(true)
    const orphan = ctl.opts!
    view.unmount()
    await act(async () => { orphan.onFinal(FINAL, FINAL_PARTS) })
    render(page('a'))
    await act(async () => {})
    expect(drafts.a).toBe(`${FINAL} ${TYPED}`)
  })

  it('appends without removing anything once the draft changed after it was left', async () => {
    const view = await dictateAndStop()
    view.rerender(page('b'))
    await act(async () => {})
    drafts.a = 'Please, then'
    await act(async () => { ctl.opts!.onFinal(FINAL, FINAL_PARTS) })
    expect(drafts.a).toBe(`Please, then ${FINAL}`)
  })

  it('replaces the live words when the user came back before it finished', async () => {
    const view = await dictateAndStop()
    view.rerender(page('b'))
    await act(async () => {})
    view.rerender(page('a'))
    await act(async () => {})
    await act(async () => { ctl.opts!.onFinal(FINAL, FINAL_PARTS) })
    expect(drafts.a).toBe(FINAL)
  })

  it('reaches the chat through the inbox when the page was left', async () => {
    const view = await dictateAndStop()
    const orphan = ctl.opts!
    view.unmount()
    expect(ctl.kept, 'the drain is kept past the unmount').toBe(true)
    // An utterance that decoded to nothing is not the socket's close.
    await act(async () => { orphan.onPartial('', { parts: [''], finals: 1 }) })
    expect(_heldCount()).toBe(0)
    await act(async () => { orphan.onFinal(FINAL, FINAL_PARTS) })
    expect(_heldCount()).toBe(1)
    render(page('a'))
    await act(async () => {})
    expect(drafts.a).toBe(FINAL)
    expect(_heldCount()).toBe(0)
  })

  it('keeps Send gated on the transcript when the user comes back to the page before it finished', async () => {
    const view = await dictateAndStop()
    const orphan = ctl.opts!
    view.unmount()
    render(page('a'))
    await act(async () => {})
    expect(seen.voice!.voiceOwned && seen.voice!.voice.transcribing, 'the remounted composer still shows the drain').toBe(true)
    await act(async () => { orphan.onFinal(FINAL, FINAL_PARTS) })
    expect(drafts.a).toBe(FINAL)
    expect(seen.voice!.voiceOwned || seen.voice!.voice.transcribing).toBe(false)
  })

  it('delivers the words a left page stream kept along with the error that cut it short', async () => {
    const view = await dictateAndStop()
    const orphan = ctl.opts!
    view.unmount()
    await act(async () => { orphan.onError?.('connection lost'); orphan.onFinal(FINAL, FINAL_PARTS) })
    render(page('a'))
    await act(async () => {})
    expect(drafts.a).toBe(FINAL)
    expect(seen.voice!.voice.error).toBe('connection lost')
  })

  it('appends instead of replacing a selection made after the user came back', async () => {
    const view = await dictateAndStop()
    view.rerender(page('b'))
    await act(async () => {})
    drafts.a = 'Please, then'
    view.rerender(page('a'))
    await act(async () => {})
    seen.voice!.voiceCaretRef.current = { start: 0, end: 6 }
    await act(async () => { ctl.opts!.onFinal(FINAL, FINAL_PARTS) })
    expect(drafts.a).toBe(`Please, then ${FINAL}`)
  })

  it('ends a left page stream that transcribed nothing without touching the draft', async () => {
    const view = await dictateAndStop()
    const orphan = ctl.opts!
    view.unmount()
    await act(async () => {
      orphan.onError?.('connection lost')
      orphan.onPartial('', { parts: [''], finals: 1 }, true)
    })
    render(page('a'))
    await act(async () => {})
    expect(drafts.a).toBe('Please')
    expect(seen.voice!.voice.error).toBe('connection lost')
    expect(_heldCount()).toBe(0)
  })
})
