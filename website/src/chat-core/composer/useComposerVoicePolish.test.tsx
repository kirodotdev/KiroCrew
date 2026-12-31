import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

/* The AI transcript polish, from the composer's side.
 *
 * What is worth pinning here is not that a tidier string can replace a rougher
 * one -- it is the three refusals, because each one is a way this feature could
 * cost a user their words:
 *
 *   - the switch is the consent, so with `stt.polish` off nothing is sent at all;
 *   - the replacement only ever rewrites the span it wrote itself, and only while
 *     that span is untouched, so text typed after the transcript landed survives;
 *   - a decline, a failure or an unchanged reply leaves the composer alone.
 *
 * The engine (`useVoiceInput`) is faked so the test can invoke the delivery
 * callback directly: that callback IS the seam the real streaming final and the
 * real batch result both arrive through, so driving it exercises both origins. */

type Delivery = (text: string, sessionId: string | null, origin: 'stream' | 'batch') => void

const fx = vi.hoisted(() => {
  const captured: { onText: ((...a: never[]) => void) | null } = { onText: null }
  const polish = { fn: null as unknown }
  return { captured, polish }
})

vi.mock('../../hooks/useVoiceInput', () => ({
  // The hook hands its delivery callback in as the first argument; keep the
  // latest one so the test can play the part of the recogniser.
  useVoiceInput: (onText: (...a: never[]) => void) => {
    fx.captured.onText = onText
    return {
      recording: false, transcribing: false, sessionOwner: null, streamEnabled: false,
      toggle: vi.fn(), start: vi.fn(async () => {}), stop: vi.fn(), cancel: vi.fn(), prewarm: vi.fn(),
      error: null, level: 0, deviceLabel: '', deviceId: '', clearError: vi.fn(), partial: '',
      download: null, sampleRef: { current: {} }, switchDevice: vi.fn(), deviceSwitchIsLive: false,
    }
  },
  voiceInputSupported: true,
}))
vi.mock('../../hooks/usePushToTalk', () => ({ usePushToTalk: () => ({ config: { enabled: false, mode: 'hybrid', binding: { code: 'AltRight' }, holdMs: 500 }, phase: 'idle', holding: false }) }))
vi.mock('../../api/client', () => ({
  api: {
    sttConfig: vi.fn().mockResolvedValue({ enabled: true, available: true, provider: 'local' }),
    sttPolish: (...args: unknown[]) => (fx.polish.fn as (...a: unknown[]) => unknown)(...args),
  },
}))

import { useComposerVoice, composerVoiceInputProps, _resetMicOwner } from './useComposerVoice'
import { newOwnDraft } from './ownDraft'

const BASE = { enabled: true, available: true, streaming: false, dictation_panel: true, provider: 'local' }

function mount(polish: boolean) {
  const inputRef = { current: '' }
  const own = newOwnDraft()
  // Mutable so a test can simulate the user switching chat slots mid-flight, which
  // is the only way to exercise the response's ownership check.
  const slot = { current: 'slot-a' }
  // `staleTime: Infinity` so the seeded config is what the hook reads for the whole
  // test: the module mock's `sttConfig` resolves a DIFFERENT object with no `polish`
  // key, and letting a refetch install it turns the feature under test off midway.
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  qc.setQueryData(['sttConfig'], { ...BASE, polish })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  )
  const view = renderHook(
    () => useComposerVoice({
      sessionId: slot.current,
      inputRef,
      setInput: (v: string) => { inputRef.current = v },
      own,
    }),
    { wrapper },
  )
  const switchSlot = (id: string) => { slot.current = id; view.rerender() }
  return { view, inputRef, own, switchSlot, deliver: fx.captured.onText as unknown as Delivery }
}

let sttPolish: ReturnType<typeof vi.fn>

beforeEach(() => {
  _resetMicOwner()
  fx.captured.onText = null
  sttPolish = vi.fn()
  fx.polish.fn = sttPolish
})

describe('transcript polish — the switch is the consent', () => {
  it('sends nothing when stt.polish is off', async () => {
    const { inputRef, own, deliver } = mount(false)

    await act(async () => { deliver('hello there', 'slot-a', 'batch') })

    // The transcript still lands: the recogniser's own text is never withheld.
    expect(inputRef.current).toBe('hello there')
    expect(own.of('hello there')).toBe('hello there')
    // And no request was made at all, so an install with the switch off sends
    // nothing anywhere even if the server would have refused it.
    expect(sttPolish).not.toHaveBeenCalled()
  })
})

describe('transcript polish: never on a hands-free capture', () => {
  it('sends nothing for a duplex capture, and resumes for the next ordinary one', async () => {
    const { view, inputRef, deliver } = mount(true)

    await act(async () => { await view.result.current.startVoice({ duplex: true }) })
    await act(async () => { deliver('did you see the game', 'slot-a', 'batch') })
    expect(inputRef.current).toBe('did you see the game')
    // Words a hands-free session hears go to the agent as they are.
    expect(sttPolish).not.toHaveBeenCalled()

    sttPolish.mockResolvedValue({ ok: true, changed: false, text: 'hello', original: 'hello' })
    inputRef.current = ''
    await act(async () => { await view.result.current.startVoice() })
    await act(async () => { deliver('hello', 'slot-a', 'batch') })
    expect(sttPolish).toHaveBeenCalledWith('hello')
  })
})

describe('transcript polish — replacement', () => {
  it('replaces the transcript it wrote, after the transcript is already usable', async () => {
    sttPolish.mockResolvedValue({ ok: true, changed: true, text: 'Hello there.', original: 'hello there' })
    const { view, inputRef, own, deliver } = mount(true)

    await act(async () => { deliver('hello there', 'slot-a', 'batch') })

    // Delivered first, corrected second: the value is the raw transcript at the
    // moment the request goes out.
    expect(sttPolish).toHaveBeenCalledWith('hello there')
    await waitFor(() => expect(inputRef.current).toBe('Hello there.'))
    // A model wrote it now, so it is not the person's own text, on the field or off it.
    expect(own.of('Hello there.')).toBeUndefined()
    expect(view.result.current.lastWrite()?.polished).toBe(true)
  })

  it('rewrites only its own span, leaving text that was already in the composer', async () => {
    sttPolish.mockResolvedValue({ ok: true, changed: true, text: 'Hello there.', original: 'hello there' })
    const { inputRef, deliver } = mount(true)
    inputRef.current = 'draft:'

    await act(async () => { deliver('hello there', 'slot-a', 'batch') })

    await waitFor(() => expect(inputRef.current).toBe('draft: Hello there.'))
  })

  it('keeps the transcript when the model declines', async () => {
    sttPolish.mockResolvedValue({ ok: true, changed: false, text: 'hello there', original: 'hello there' })
    const { inputRef, deliver } = mount(true)

    await act(async () => { deliver('hello there', 'slot-a', 'batch') })
    await act(async () => { await Promise.resolve() })

    expect(inputRef.current).toBe('hello there')
  })

  it('keeps the transcript when the request fails, and surfaces no error', async () => {
    sttPolish.mockRejectedValue(new Error('boom'))
    const { view, inputRef, deliver } = mount(true)

    await act(async () => { deliver('hello there', 'slot-a', 'batch') })
    await act(async () => { await Promise.resolve() })

    expect(inputRef.current).toBe('hello there')
    // A failed polish costs the user nothing, so it is not their problem to read.
    expect(view.result.current.voice.error).toBeFalsy()
  })
})

describe('transcript polish — never overwrites the user', () => {
  it('drops the replacement when the user typed after the transcript landed', async () => {
    let release: (v: unknown) => void = () => {}
    sttPolish.mockReturnValue(new Promise(res => { release = res }))
    const { inputRef, deliver } = mount(true)

    await act(async () => { deliver('hello there', 'slot-a', 'batch') })
    expect(inputRef.current).toBe('hello there')

    // The user keeps typing while the correction is in flight.
    inputRef.current = 'hello there, and one more thing'

    await act(async () => {
      release({ ok: true, changed: true, text: 'Hello there.', original: 'hello there' })
      await Promise.resolve()
    })

    // Untouched. A merge here would have deleted what they wrote.
    expect(inputRef.current).toBe('hello there, and one more thing')
  })

  it('drops the replacement when the draft was sent and the same text retyped', async () => {
    // Same slot, same bytes, different DRAFT. The value check cannot separate "still
    // the transcript I polished" from "a draft the user typed that happens to read the
    // same", so a send advances the content's identity and the late reply is refused.
    let release: (v: unknown) => void = () => {}
    sttPolish.mockImplementation(() => new Promise(r => { release = r }))
    const { view, inputRef, deliver } = mount(true)
    await act(async () => { deliver('deploy the service', 'slot-a', 'batch') })
    expect(inputRef.current).toBe('deploy the service')

    // Sent: the composer is cleared, then the user types the same words by hand.
    await act(async () => { view.result.current.disarmForSend() })
    inputRef.current = 'deploy the service'

    await act(async () => {
      release({ changed: true, text: 'Deploy the service.', original: 'deploy the service' })
    })
    // Their typing stands: this draft is theirs, not the transcript that was polished.
    expect(inputRef.current).toBe('deploy the service')
  })

  it('drops the replacement when the user switched slots, even with an identical draft', async () => {
    // The value check alone cannot catch this: two composers routinely hold
    // byte-identical drafts -- an empty one is the common case -- so a late reply for
    // slot A passed it and rewrote slot B's draft. Identity has to be checked as
    // identity, captured when the request goes out rather than read when it returns.
    let release: (v: unknown) => void = () => {}
    sttPolish.mockImplementation(() => new Promise(r => { release = r }))
    const { inputRef, deliver, switchSlot } = mount(true)
    await act(async () => { deliver('deploy the service', 'slot-a', 'batch') })
    expect(inputRef.current).toBe('deploy the service')

    switchSlot('slot-b')
    await act(async () => {
      release({ changed: true, text: 'Deploy the service.', original: 'deploy the service' })
    })
    // Untouched: the reply belonged to slot-a and slot-a is no longer the composer.
    expect(inputRef.current).toBe('deploy the service')
  })

  it('drops the replacement when the composer was cleared by a send', async () => {
    let release: (v: unknown) => void = () => {}
    sttPolish.mockReturnValue(new Promise(res => { release = res }))
    const { inputRef, deliver } = mount(true)

    await act(async () => { deliver('hello there', 'slot-a', 'batch') })
    inputRef.current = ''

    await act(async () => {
      release({ ok: true, changed: true, text: 'Hello there.', original: 'hello there' })
      await Promise.resolve()
    })

    // The message is already gone; putting a corrected copy of it back into an
    // empty composer would be a phantom draft the user never asked for.
    expect(inputRef.current).toBe('')
  })
})

describe('transcript polish — the notice belongs to the delivery it describes', () => {
  /* One channel, two lifetimes.
   *
   * `useVoiceInput.start()` clears its own error before every capture, so the
   * composer's error has always described the capture on screen. The cleanup
   * failure joined that channel without joining that lifetime, and the channel
   * is not only a notice: `ChatInput`'s `showDictation` gate blanks the live
   * dictation panel whenever `voiceError` is set, on the premise that an error
   * there means the microphone. A cleanup that failed says nothing about the
   * microphone. */

  it('stops reporting a failed cleanup once a later dictation lands cleanly', async () => {
    sttPolish.mockRejectedValueOnce(new Error('boom'))
    const { view, deliver } = mount(true)

    await act(async () => { deliver('hello there', 'slot-a', 'batch') })
    await act(async () => { await Promise.resolve() })
    // Precondition, or this proves nothing: the notice is genuinely up.
    expect(composerVoiceInputProps(view.result.current).voiceError).toBeTruthy()

    // A second dictation, whose cleanup runs and returns without failing.
    sttPolish.mockResolvedValue({ ok: true, changed: false, text: 'goodbye', original: 'goodbye' })
    await act(async () => { deliver('goodbye', 'slot-a', 'batch') })
    await act(async () => { await Promise.resolve() })
    expect(sttPolish).toHaveBeenCalledTimes(2)

    // What is being reported as failed is a cleanup that ran and did not fail.
    expect(composerVoiceInputProps(view.result.current).voiceError).toBeNull()
  })

  it('does not outlive the draft it describes, once that draft is sent', async () => {
    sttPolish.mockRejectedValue(new Error('boom'))
    const { view, inputRef, deliver } = mount(true)

    await act(async () => { deliver('hello there', 'slot-a', 'batch') })
    await act(async () => { await Promise.resolve() })
    expect(composerVoiceInputProps(view.result.current).voiceError).toBeTruthy()

    // Sent: the composer is empty, so the notice has nothing left to point at.
    await act(async () => { view.result.current.disarmForSend() })
    inputRef.current = ''

    expect(composerVoiceInputProps(view.result.current).voiceError).toBeNull()
  })

  it('does not follow the user into another slot', async () => {
    sttPolish.mockRejectedValue(new Error('boom'))
    const { view, deliver, switchSlot } = mount(true)

    await act(async () => { deliver('hello there', 'slot-a', 'batch') })
    await act(async () => { await Promise.resolve() })
    expect(composerVoiceInputProps(view.result.current).voiceError).toBeTruthy()

    // slot-b never dictated anything, so it has no cleanup to report on.
    await act(async () => { switchSlot('slot-b') })

    expect(composerVoiceInputProps(view.result.current).voiceError).toBeNull()
  })

  it('does not carry a failed cleanup into the next capture', async () => {
    sttPolish.mockRejectedValue(new Error('boom'))
    const { view, deliver } = mount(true)

    await act(async () => { deliver('hello there', 'slot-a', 'batch') })
    await act(async () => { await Promise.resolve() })
    expect(composerVoiceInputProps(view.result.current).voiceError).toBeTruthy()

    // The user starts dictating again. The engine clears the capture's own half
    // here; this pins the composer's half to the same lifetime.
    await act(async () => { await view.result.current.startVoice() })

    expect(composerVoiceInputProps(view.result.current).voiceError).toBeNull()
  })
})

describe('transcript polish — a late rejection does not resurrect the notice', () => {
  /* The four tests above let the request REJECT before the lifecycle event, so
   * the clear ran after `setPolishError` had already fired. The actual race is
   * the other order: the server allows up to `_POLISH_TIMEOUT_SECS`, and a
   * transport drop or gateway restart can reject AFTER a new capture, a send or
   * a slot change has already cleared the notice. These three settle the
   * rejection last, so the only thing that can keep the notice down is the
   * guard inside `.catch` itself. The new-capture case is why the capture
   * generation is checked and not just owner/epoch: `startVoice` clears the
   * notice and bumps `startGenRef` but does NOT bump `composerEpochRef`. */

  it('a rejection that settles after the next capture leaves the fresh waveform alone', async () => {
    let reject: (e: unknown) => void = () => {}
    sttPolish.mockImplementation(() => new Promise((_res, rej) => { reject = rej }))
    const { view, deliver } = mount(true)

    await act(async () => { deliver('hello there', 'slot-a', 'batch') })
    // In flight, not yet settled: the notice is not up yet.
    expect(composerVoiceInputProps(view.result.current).voiceError).toBeNull()

    // A new capture starts and clears the composer's error half.
    await act(async () => { await view.result.current.startVoice() })
    // Only now does the earlier request fail.
    await act(async () => { reject(new Error('boom')); await Promise.resolve() })

    // The notice belongs to the finished delivery, not this working mic.
    expect(composerVoiceInputProps(view.result.current).voiceError).toBeNull()
  })

  it('a rejection that settles after a send does not re-report the gone draft', async () => {
    let reject: (e: unknown) => void = () => {}
    sttPolish.mockImplementation(() => new Promise((_res, rej) => { reject = rej }))
    const { view, inputRef, deliver } = mount(true)

    await act(async () => { deliver('hello there', 'slot-a', 'batch') })
    expect(composerVoiceInputProps(view.result.current).voiceError).toBeNull()

    // Sent: the composer is cleared, so the draft the notice described is gone.
    await act(async () => { view.result.current.disarmForSend() })
    inputRef.current = ''
    await act(async () => { reject(new Error('boom')); await Promise.resolve() })

    expect(composerVoiceInputProps(view.result.current).voiceError).toBeNull()
  })

  it('a rejection that settles after a slot change does not follow the user', async () => {
    let reject: (e: unknown) => void = () => {}
    sttPolish.mockImplementation(() => new Promise((_res, rej) => { reject = rej }))
    const { view, deliver, switchSlot } = mount(true)

    await act(async () => { deliver('hello there', 'slot-a', 'batch') })
    expect(composerVoiceInputProps(view.result.current).voiceError).toBeNull()

    // The user moved to a slot that never dictated.
    await act(async () => { switchSlot('slot-b') })
    await act(async () => { reject(new Error('boom')); await Promise.resolve() })

    expect(composerVoiceInputProps(view.result.current).voiceError).toBeNull()
  })
})
