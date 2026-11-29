import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'

import { PANE_LOG_PREFIX } from '../../lib/paneLog'
import { COMPOSER_LOG_LINES_PER_MINUTE, composerLockReason, useComposerEditableLog, type ComposerLockState } from './editableLog'

const IDLE: ComposerLockState = {
  disabled: false, optimizing: false, typingLocked: false, streamingDictation: false, voiceRecording: false, voiceTranscribing: false,
}
const LINE = new RegExp(`^\\${PANE_LOG_PREFIX} composer editable=(true|false) reason=([a-z_]+) id=[a-z0-9]+\\.\\d+ seq=(\\d+)$`)

let info: ReturnType<typeof vi.spyOn>
const composerLines = () => info.mock.calls.map(call => String(call[0])).filter(line => line.startsWith(`${PANE_LOG_PREFIX} composer `))

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-11-28T12:00:00Z'))
  info = vi.spyOn(console, 'info').mockImplementation(() => {})
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('composerLockReason', () => {
  it('names the first lock that holds; voice capture and transcription leave the box typeable', () => {
    expect(composerLockReason(IDLE)).toEqual({ editable: true, reason: 'none' })
    expect(composerLockReason({ ...IDLE, disabled: true, optimizing: true })).toEqual({ editable: false, reason: 'disabled' })
    expect(composerLockReason({ ...IDLE, optimizing: true, typingLocked: true })).toEqual({ editable: false, reason: 'optimizing' })
    expect(composerLockReason({ ...IDLE, typingLocked: true })).toEqual({ editable: false, reason: 'typing_locked' })
    // Streaming dictation is a recording too; the read-only state wins.
    expect(composerLockReason({ ...IDLE, streamingDictation: true, voiceRecording: true })).toEqual({ editable: false, reason: 'streaming_dictation' })
    expect(composerLockReason({ ...IDLE, voiceRecording: true })).toEqual({ editable: true, reason: 'voice_recording' })
    expect(composerLockReason({ ...IDLE, voiceTranscribing: true })).toEqual({ editable: true, reason: 'voice_transcribing' })
  })
})

describe('useComposerEditableLog', () => {
  it('writes one line per transition and nothing for a composer that mounts editable or re-renders unchanged', () => {
    const { rerender } = renderHook((state: ComposerLockState) => useComposerEditableLog(state), { initialProps: IDLE })
    rerender({ ...IDLE })
    expect(composerLines()).toEqual([])
    rerender({ ...IDLE, voiceTranscribing: true })
    rerender({ ...IDLE, voiceTranscribing: true })
    rerender(IDLE)
    const lines = composerLines()
    expect(lines.map(line => line.match(LINE)?.slice(1))).toEqual([
      ['true', 'voice_transcribing', '1'],
      ['true', 'none', '2'],
    ])
  })

  it('writes a composer that mounts locked', () => {
    renderHook(() => useComposerEditableLog({ ...IDLE, typingLocked: true }))
    expect(composerLines().map(line => line.match(LINE)?.slice(1))).toEqual([['false', 'typing_locked', '1']])
  })

  it('caps a flapping composer at 20 lines a minute and still writes the state it settled in', () => {
    const { rerender } = renderHook((state: ComposerLockState) => useComposerEditableLog(state), { initialProps: IDLE })
    for (let i = 0; i < 40; i += 1) {
      act(() => { vi.advanceTimersByTime(1000) })
      rerender(i % 2 === 0 ? { ...IDLE, streamingDictation: true, voiceRecording: true } : IDLE)
    }
    expect(composerLines()).toHaveLength(COMPOSER_LOG_LINES_PER_MINUTE)
    // The 40th transition left the composer editable; it lands once the first
    // line leaves the minute, carrying its own sequence number.
    act(() => { vi.advanceTimersByTime(60_000) })
    const lines = composerLines()
    expect(lines).toHaveLength(COMPOSER_LOG_LINES_PER_MINUTE + 1)
    expect(lines.at(-1)?.match(LINE)?.slice(1)).toEqual(['true', 'none', '40'])
  })
})
