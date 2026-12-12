import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, renderHook, screen, act } from '@testing-library/react'
import { SILENT_INPUT_WARN_MS, useSilentInput } from './useSilentInput'
import VoiceStatusBar from '../components/VoiceStatusBar'
import VoiceDictationPanel from '../components/VoiceDictationPanel'
import { createAudioSample } from './mic'

const WARNING = 'No sound from your microphone. Is it muted?'

describe('useSilentInput', () => {
  // A meter reading a running audio context, so its silence is a measurement.
  let measuring: { current: ReturnType<typeof createAudioSample> }
  beforeEach(() => {
    vi.useFakeTimers()
    measuring = { current: { ...createAudioSample(), measuring: true, signal: false } }
  })
  afterEach(() => { vi.useRealTimers() })

  it('reports a capture that has carried no signal for the whole window', () => {
    const { result } = renderHook(() => useSilentInput(true, measuring))
    act(() => { vi.advanceTimersByTime(SILENT_INPUT_WARN_MS - 1) })
    expect(result.current).toBe(false)
    act(() => { vi.advanceTimersByTime(1) })
    expect(result.current).toBe(true)
  })

  it('never reports silence from a meter that is not measuring', () => {
    const idle = { current: createAudioSample() }
    const { result } = renderHook(() => useSilentInput(true, idle))
    act(() => { vi.advanceTimersByTime(SILENT_INPUT_WARN_MS * 2) })
    expect(result.current).toBe(false)
    const { result: noSample } = renderHook(() => useSilentInput(true, null))
    act(() => { vi.advanceTimersByTime(SILENT_INPUT_WARN_MS * 2) })
    expect(noSample.current).toBe(false)
  })

  it('counts the window from when a late-starting meter begins measuring', () => {
    const late = { current: createAudioSample() }
    const { result } = renderHook(() => useSilentInput(true, late))
    act(() => { vi.advanceTimersByTime(SILENT_INPUT_WARN_MS * 2) })
    expect(result.current).toBe(false)
    late.current.measuring = true
    act(() => { vi.advanceTimersByTime(SILENT_INPUT_WARN_MS - 250) })
    expect(result.current).toBe(false)
    act(() => { vi.advanceTimersByTime(250) })
    expect(result.current).toBe(true)
  })

  it('clears once signal arrives, and a later pause does not raise it again', () => {
    const { result } = renderHook(() => useSilentInput(true, measuring))
    act(() => { vi.advanceTimersByTime(SILENT_INPUT_WARN_MS) })
    expect(result.current).toBe(true)
    measuring.current.signal = true
    act(() => { vi.advanceTimersByTime(250) })
    expect(result.current).toBe(false)
    measuring.current.signal = false
    act(() => { vi.advanceTimersByTime(SILENT_INPUT_WARN_MS * 2) })
    expect(result.current).toBe(false)
  })

  it('never reports a quiet mic, nor a sound heard between two polls', () => {
    // Room noise under the meter's first quantized step: level 0, yet signal,
    // latched by the meter until the hook's next poll reads it.
    const { result } = renderHook(() => useSilentInput(true, measuring))
    act(() => { vi.advanceTimersByTime(100) })
    measuring.current.signal = true
    act(() => { vi.advanceTimersByTime(SILENT_INPUT_WARN_MS * 2) })
    expect(result.current).toBe(false)
  })

  it('stays quiet while inactive and restarts the window when it becomes active', () => {
    const { result, rerender } = renderHook(({ active }) => useSilentInput(active, measuring), { initialProps: { active: false } })
    act(() => { vi.advanceTimersByTime(SILENT_INPUT_WARN_MS * 2) })
    expect(result.current).toBe(false)
    rerender({ active: true })
    act(() => { vi.advanceTimersByTime(SILENT_INPUT_WARN_MS) })
    expect(result.current).toBe(true)
    rerender({ active: false })
    expect(result.current).toBe(false)
    rerender({ active: true })
    expect(result.current).toBe(false)
  })
})

describe('silent-input warning on the dictation surfaces', () => {
  it('shows on the recording status bar, and not while muted', () => {
    const { rerender } = render(<VoiceStatusBar recording level={0} silentInput onSelectDevice={() => {}} />)
    expect(screen.getByTestId('voice-status-silent').textContent).toBe(WARNING)
    rerender(<VoiceStatusBar recording level={0} muted silentInput onSelectDevice={() => {}} />)
    expect(screen.queryByTestId('voice-status-silent')).toBeNull()
  })

  it('takes the place of the dictation panel listening label', () => {
    const sampleRef = { current: createAudioSample() }
    const { rerender } = render(<VoiceDictationPanel sampleRef={sampleRef} onSelectDevice={() => {}} silentInput />)
    expect(screen.getByTestId('voice-dictation-silent').textContent).toBe(WARNING)
    expect(screen.queryByText('Listening')).toBeNull()
    rerender(<VoiceDictationPanel sampleRef={sampleRef} onSelectDevice={() => {}} />)
    expect(screen.queryByTestId('voice-dictation-silent')).toBeNull()
    expect(screen.getByText('Listening')).toBeTruthy()
  })
})
