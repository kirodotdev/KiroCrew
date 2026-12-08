// The composer's Escape gate closes the chat side panel as its last step: only
// a bare Escape nothing else took, and only when the host passed the close.
import { describe, it, expect, vi, afterEach } from 'vitest'
import { renderHook } from '@testing-library/react'
import type { RefObject } from 'react'
import { useComposerOptimizeEscape, type ComposerEscapeEvent } from '../components/chat-input/optimizeEscape'
import { noteEscapeStoppedSpeech } from '../utils/speechStopKey'

type Opts = Parameters<typeof useComposerOptimizeEscape>[0]

const ref = (on: boolean): RefObject<boolean> => ({ current: on })

function base(over: Partial<Opts> = {}): Opts {
  return {
    anyPickerOpenRef: ref(false),
    voiceRecording: false,
    voiceDrainCancellable: false,
    hasApproval: false,
    approvalNudgeActive: false,
    optimizingRef: ref(false),
    onCancelOptimize: vi.fn(),
    onCloseSidePanel: vi.fn(),
    ...over,
  }
}

const escapeEvent = () => new KeyboardEvent('keydown', { key: 'Escape', cancelable: true })

function run(opts: Opts, composing = false, native: Event = escapeEvent()) {
  const e = { preventDefault: vi.fn() } satisfies ComposerEscapeEvent
  const { result } = renderHook(() => useComposerOptimizeEscape(opts))
  return { claimed: result.current(e, { native, composing }), e }
}

afterEach(() => { document.body.replaceChildren() })

describe('useComposerOptimizeEscape: closing the side panel', () => {
  it('an unclaimed Escape closes the panel and claims the key', () => {
    const onCloseSidePanel = vi.fn()
    const { claimed, e } = run(base({ onCloseSidePanel }))
    expect(claimed).toBe(true)
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
    expect(e.preventDefault).toHaveBeenCalledTimes(1)
  })

  it('without the close the gate claims nothing, as before', () => {
    expect(run(base()).claimed).toBe(true)
    const { claimed, e } = run(base({ onCloseSidePanel: undefined }))
    expect(claimed).toBe(false)
    expect(e.preventDefault).not.toHaveBeenCalled()
  })

  it('an in-flight optimize is cancelled instead of closing the panel', () => {
    const onCancelOptimize = vi.fn()
    const onCloseSidePanel = vi.fn()
    expect(run(base({ optimizingRef: ref(true), onCancelOptimize, onCloseSidePanel })).claimed).toBe(true)
    expect(onCancelOptimize).toHaveBeenCalledTimes(1)
    expect(onCloseSidePanel).not.toHaveBeenCalled()
    // Once the optimize is over, the same press closes the panel.
    expect(run(base({ optimizingRef: ref(false), onCancelOptimize, onCloseSidePanel })).claimed).toBe(true)
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
    expect(onCancelOptimize).toHaveBeenCalledTimes(1)
  })

  it('a press already defaultPrevented does not close the panel', () => {
    const onCloseSidePanel = vi.fn()
    const native = escapeEvent()
    native.preventDefault()
    expect(run(base({ onCloseSidePanel }), false, native).claimed).toBe(false)
    expect(onCloseSidePanel).not.toHaveBeenCalled()
    expect(run(base({ onCloseSidePanel })).claimed).toBe(true)
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
  })

  it('yields to a picker, dictation, an approval, IME, a voice read-back stop, a dialog and an Escape owner', () => {
    const onCloseSidePanel = vi.fn()
    const opts = (over: Partial<Opts> = {}) => base({ onCloseSidePanel, ...over })
    expect(run(opts({ anyPickerOpenRef: ref(true) })).claimed).toBe(false)
    expect(run(opts({ voiceRecording: true })).claimed).toBe(false)
    expect(run(opts({ voiceDrainCancellable: true })).claimed).toBe(false)
    expect(run(opts({ hasApproval: true })).claimed).toBe(false)
    expect(run(opts({ approvalNudgeActive: true })).claimed).toBe(false)
    expect(run(opts(), true).claimed).toBe(false)
    const spoken = escapeEvent()
    noteEscapeStoppedSpeech(spoken)
    expect(run(opts(), false, spoken).claimed).toBe(false)
    for (const [attr, value] of [['role', 'dialog'], ['data-escape-owner', '']]) {
      const owner = document.createElement('div')
      owner.setAttribute(attr, value)
      document.body.appendChild(owner)
      expect(run(opts()).claimed).toBe(false)
      owner.remove()
    }
    expect(onCloseSidePanel).not.toHaveBeenCalled()
    // With none of them in the way, the same gate closes the panel.
    expect(run(opts()).claimed).toBe(true)
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
  })
})
