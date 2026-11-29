/**
 * The composer's editable record, through the real ChatInput: a lock and its
 * release each write one `[pane] composer` line with the reason, and typing in
 * an editable composer writes none (website/src/components/chat-input/editableLog.ts).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'
import ChatInput from '../components/ChatInput'
import { ComposerVoiceSliceOverride } from '../chat-core/composer/Composer'
import { PANE_LOG_PREFIX } from '../lib/paneLog'
import { createAudioSample } from '../hooks/mic'
import { renderWithProviders } from './helpers'

const base = { onChange: vi.fn(), onSend: vi.fn() }

let info: ReturnType<typeof vi.spyOn>
const composerLines = () => info.mock.calls.map(call => String(call[0]))
  .filter(line => line.startsWith(`${PANE_LOG_PREFIX} composer `))
  .map(line => line.replace(/ id=\S+ seq=\d+$/, ''))

beforeEach(() => {
  info = vi.spyOn(console, 'info').mockImplementation(() => {})
  // Reduced motion turns the dictation panel off, and with it the read-only state.
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: false, media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('ChatInput editable record', () => {
  it('writes one line when transcription starts and one when it ends', () => {
    const { rerender } = renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceTranscribing: false }}><ChatInput {...base} value="" /></ComposerVoiceSliceOverride>,
    )
    rerender(<ComposerVoiceSliceOverride inputProps={{ voiceTranscribing: true }}><ChatInput {...base} value="" /></ComposerVoiceSliceOverride>)
    rerender(<ComposerVoiceSliceOverride inputProps={{ voiceTranscribing: false }}><ChatInput {...base} value="" /></ComposerVoiceSliceOverride>)
    expect(composerLines()).toEqual([
      `${PANE_LOG_PREFIX} composer editable=true reason=voice_transcribing`,
      `${PANE_LOG_PREFIX} composer editable=true reason=none`,
    ])
  })

  it('says not editable exactly while streaming dictation makes the box read-only', () => {
    const recording = { voiceRecording: true, voiceTransport: 'stream' as const, voiceDictationPanel: true, voiceSampleRef: { current: createAudioSample() } }
    const { rerender } = renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={recording}><ChatInput {...base} value="" /></ComposerVoiceSliceOverride>,
    )
    const textBox = screen.getByLabelText('Message input') as HTMLTextAreaElement
    expect(textBox.readOnly).toBe(true)
    rerender(<ComposerVoiceSliceOverride inputProps={{ ...recording, voiceTransport: 'batch' }}><ChatInput {...base} value="" /></ComposerVoiceSliceOverride>)
    expect(textBox.readOnly).toBe(false)
    rerender(<ComposerVoiceSliceOverride inputProps={{ ...recording, voiceRecording: false }}><ChatInput {...base} value="" /></ComposerVoiceSliceOverride>)
    expect(composerLines()).toEqual([
      `${PANE_LOG_PREFIX} composer editable=false reason=streaming_dictation`,
      `${PANE_LOG_PREFIX} composer editable=true reason=voice_recording`,
      `${PANE_LOG_PREFIX} composer editable=true reason=none`,
    ])
  })

  it('records a typing lock and a disabled composer as not editable', () => {
    const { rerender } = renderWithProviders(<ChatInput {...base} value="" typingLock={{ holderName: 'Alice' }} />)
    rerender(<ChatInput {...base} value="" disabled />)
    expect(composerLines()).toEqual([
      `${PANE_LOG_PREFIX} composer editable=false reason=typing_locked`,
      `${PANE_LOG_PREFIX} composer editable=false reason=disabled`,
    ])
  })

  it('writes nothing while the user types, and never the draft', () => {
    const { rerender } = renderWithProviders(<ChatInput {...base} value="" />)
    fireEvent.change(screen.getByLabelText('Message input'), { target: { value: 'secret plan' } })
    rerender(<ChatInput {...base} value="secret plan" />)
    expect(composerLines()).toEqual([])
    expect(info.mock.calls.some(call => String(call[0]).includes('secret plan'))).toBe(false)
  })
})
