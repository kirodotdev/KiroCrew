import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import type { RootState } from '../store'
import ChatInput from '../components/ChatInput'
import { ComposerVoiceSliceOverride } from '../chat-core/composer/Composer'
import ChatInputSource from '../components/ChatInput.tsx?raw'
import VoiceControlsSource from '../components/chat-input/VoiceControls.tsx?raw'
import { createAudioSample } from '../hooks/mic'

/**
 * Dictation status surfaces, persistent editor, and the Escape affordance.
 *
 * The panel is gated on two independent conditions (setting on, motion not
 * reduced) and deliberately yields to the status bar on a
 * mic error, since only the bar can surface a dismissible error.
 */

const sampleRef = { current: createAudioSample() }

const base = {
  value: '',
  onChange: vi.fn(),
  onSend: vi.fn(),
}

beforeEach(() => {
  vi.restoreAllMocks()
  localStorage.clear()
  vi.stubGlobal('matchMedia', (q: string) => ({
    matches: false,
    media: q,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }))
})

describe('ChatInput — dictation panel', () => {
  it('shows the dictation panel instead of the status bar while recording', () => {
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, voiceDictationPanel: true, voiceSampleRef: sampleRef, voiceDeviceLabel: "Mic" }}><ChatInput {...base} /></ComposerVoiceSliceOverride>,
    )
    expect(screen.getByTestId('voice-dictation-panel')).toBeInTheDocument()
    // The old thin bar's label must not also be on screen.
    expect(screen.queryByText('Recording')).toBeNull()
  })

  it('drops the click-the-mic-to-send hint once the user edited a submit-on-release capture', () => {
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, voiceDictationPanel: true, voiceSampleRef: sampleRef, voiceTransport: 'stream', voiceSubmitOnRelease: true, voiceEditedDuringCapture: true, onVoiceToggle: vi.fn() }}><ChatInput {...base} /></ComposerVoiceSliceOverride>,
    )
    expect(screen.getByText('Esc to cancel, Enter to send')).toBeInTheDocument()
    expect(screen.queryByText(/click the mic to send/)).toBeNull()
    expect(screen.getByRole('button', { name: 'Stop recording' })).toBeInTheDocument()
  })

  it('keeps the thin status bar when the setting is off', () => {
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, voiceDictationPanel: false, voiceSampleRef: sampleRef }}><ChatInput {...base} /></ComposerVoiceSliceOverride>,
    )
    expect(screen.queryByTestId('voice-dictation-panel')).toBeNull()
    expect(screen.getByText('Recording')).toBeInTheDocument()
  })

  it('falls back to the status bar on a mic error so the error stays dismissible', () => {
    const onClearVoiceError = vi.fn()
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, voiceDictationPanel: true, voiceSampleRef: sampleRef, voiceError: "Microphone permission denied.", onClearVoiceError: onClearVoiceError }}>
        <ChatInput
          {...base}
        />
      </ComposerVoiceSliceOverride>,
    )
    expect(screen.queryByTestId('voice-dictation-panel')).toBeNull()
    expect(screen.getByText('Microphone permission denied.')).toBeInTheDocument()
  })

  it('renders neither surface when not recording', () => {
    renderWithProviders(<ComposerVoiceSliceOverride inputProps={{ voiceDictationPanel: true, voiceSampleRef: sampleRef }}><ChatInput {...base} /></ComposerVoiceSliceOverride>)
    expect(screen.queryByTestId('voice-dictation-panel')).toBeNull()
    expect(screen.queryByText('Recording')).toBeNull()
  })

  it('keeps the text box visible above the strip, so dictation lands in it', () => {
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, voiceDictationPanel: true, voiceSampleRef: sampleRef }}>
        <ChatInput
          {...base}
          value="summarize the startup fix"
        />
      </ComposerVoiceSliceOverride>,
    )
    expect(screen.getByTestId('voice-dictation-panel')).toBeInTheDocument()
    const ta = screen.getByLabelText('Message input')
    expect(ta.parentElement?.className).not.toContain('sr-only')
    expect(document.activeElement).toBe(ta)
  })

  it.each([['stt_model_invalid', 1], ['stt_decode_failed', 0]])('links Settings, Voice for a refused model file only (%s)', (voiceErrorCode, links) => {
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceError: 'notes.bin is not usable.', voiceErrorCode }}>
        <ChatInput {...base} value="" />
      </ComposerVoiceSliceOverride>,
    )
    expect(screen.getByTestId('voice-status-error')).toHaveTextContent('notes.bin is not usable.')
    const found = screen.queryAllByRole('link', { name: 'Settings → Voice' })
    expect(found.map(a => a.getAttribute('href'))).toEqual(Array(links).fill('/settings/voice'))
  })

  it('leaves the textarea visible when the panel is not showing', () => {
    renderWithProviders(<ChatInput {...base} value="hello" />)
    const ta = screen.getByLabelText('Message input')
    expect(ta.parentElement?.className).not.toContain('sr-only')
  })

  it('keeps the same visible text box when a live transcript wraps onto another line', () => {
    const inputProps = { voiceRecording: true, voiceDictationPanel: true, voiceSampleRef: sampleRef, voiceTransport: 'stream' as const }
    const { rerender } = renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={inputProps}>
        <ChatInput {...base} value="first line" />
      </ComposerVoiceSliceOverride>,
    )
    const textBox = screen.getByLabelText('Message input')
    rerender(
      <ComposerVoiceSliceOverride inputProps={inputProps}>
        <ChatInput {...base} value={'first line\nsecond line'} />
      </ComposerVoiceSliceOverride>,
    )
    expect(screen.getByLabelText('Message input')).toBe(textBox)
    expect(textBox).toHaveValue('first line\nsecond line')
    expect(textBox.parentElement?.className).not.toContain('sr-only')
  })

  it('keeps the editor editable while streaming capture runs', () => {
    const onChange = vi.fn()
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{
        voiceRecording: true,
        voiceTransport: 'stream',
        voiceDictationPanel: true,
        voiceSampleRef: sampleRef,
      }}>
        <ChatInput {...base} onChange={onChange} value="live words" />
      </ComposerVoiceSliceOverride>,
    )
    const textBox = screen.getByLabelText('Message input') as HTMLTextAreaElement
    expect(textBox.readOnly).toBe(false)
    expect(textBox).not.toHaveAttribute('aria-readonly')
    fireEvent.change(textBox, { target: { value: 'live words!' } })
    expect(onChange).toHaveBeenCalledWith('live words!')
  })

  it('reports textarea user input but not a controlled dictation write', () => {
    const onVoiceUserInput = vi.fn()
    const inputProps = { voiceRecording: true, onVoiceUserInput }
    const view = renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={inputProps}>
        <ChatInput {...base} value="" />
      </ComposerVoiceSliceOverride>,
    )
    const textBox = screen.getByLabelText('Message input')

    fireEvent.input(textBox, { target: { value: 'a' } })
    expect(onVoiceUserInput).toHaveBeenCalledTimes(1)
    onVoiceUserInput.mockClear()

    view.rerender(
      <ComposerVoiceSliceOverride inputProps={inputProps}>
        <ChatInput {...base} value="dictated" />
      </ComposerVoiceSliceOverride>,
    )
    expect(onVoiceUserInput).not.toHaveBeenCalled()
  })

  it.each(['beforeinput', 'paste', 'cut', 'drop'])('reports a no-op %s event as user input', type => {
    const onVoiceUserInput = vi.fn()
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, onVoiceUserInput }}>
        <ChatInput {...base} value="" />
      </ComposerVoiceSliceOverride>,
    )
    const textBox = screen.getByLabelText('Message input')
    textBox.addEventListener(type, event => event.stopPropagation(), { once: true })

    fireEvent(textBox, new Event(type, { bubbles: true, cancelable: true }))
    expect(onVoiceUserInput).toHaveBeenCalledTimes(1)
  })

  it('keeps file-only clipboard attachments available during streaming capture', () => {
    const onUploadFiles = vi.fn()
    const file = new File(['image'], 'capture.png', { type: 'image/png' })
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{
        voiceRecording: true,
        voiceTransport: 'stream',
        voiceDictationPanel: true,
        voiceSampleRef: sampleRef,
      }}>
        <ChatInput {...base} onUploadFiles={onUploadFiles} value="live words" />
      </ComposerVoiceSliceOverride>,
    )
    fireEvent.paste(screen.getByLabelText('Message input'), {
      clipboardData: {
        types: ['Files'],
        items: [{ kind: 'file', getAsFile: () => file }],
        getData: () => '',
      },
    })
    expect(onUploadFiles).toHaveBeenCalledWith([file])
  })

  it('puts a keystroke right after a mid-draft partial at the retained caret', () => {
    const onChange = vi.fn()
    const voiceCaretRef = { current: { start: 2, end: 2 } as { start: number; end: number } | null }
    const voicePendingCaretRef = { current: null as number | null }
    const inputProps = { voiceRecording: true, voiceTransport: 'stream' as const, voiceCaretRef, voicePendingCaretRef }
    const view = renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={inputProps}><ChatInput {...base} onChange={onChange} value="Hi world" /></ComposerVoiceSliceOverride>,
    )
    const textBox = screen.getByLabelText('Message input') as HTMLTextAreaElement
    voicePendingCaretRef.current = 6
    view.rerender(
      <ComposerVoiceSliceOverride inputProps={inputProps}><ChatInput {...base} onChange={onChange} value="Hi foo world" /></ComposerVoiceSliceOverride>,
    )
    const at = textBox.selectionStart
    fireEvent.change(textBox, { target: { value: `${textBox.value.slice(0, at)}!${textBox.value.slice(at)}` } })
    expect(onChange).toHaveBeenLastCalledWith('Hi foo! world')
  })

  it('keeps composer and voice transitions free of overlapping size projection', () => {
    expect(ChatInputSource).toContain("layout={inlineToolbarWhileFits && !reduceMotion && manualHeight === null ? 'position' : false}")
    expect(ChatInputSource).not.toContain('layout={!reduceMotion && manualHeight === null}')
    expect(VoiceControlsSource).toContain('<AnimatePresence initial={false} mode="wait">')
  })
})

describe('ChatInput — dictation panel reduced motion', () => {
  it('falls back to the status bar under reduced motion', () => {
    vi.stubGlobal('matchMedia', (q: string) => ({
      matches: q === '(prefers-reduced-motion: reduce)',
      media: q,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }))
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, voiceDictationPanel: true, voiceSampleRef: sampleRef }}>
        <ChatInput {...base} />
      </ComposerVoiceSliceOverride>,
    )
    expect(screen.queryByTestId('voice-dictation-panel')).toBeNull()
    expect(screen.getByText('Recording')).toBeInTheDocument()
  })
})

describe('ChatInput — Escape while recording', () => {
  it('stops recording when focus is on the textarea', () => {
    const onVoiceToggle = vi.fn()
    renderWithProviders(<ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, onVoiceToggle: onVoiceToggle }}><ChatInput {...base} /></ComposerVoiceSliceOverride>)
    fireEvent.keyDown(screen.getByLabelText('Message input'), { key: 'Escape' })
    expect(onVoiceToggle).toHaveBeenCalledTimes(1)
  })

  it('stops recording when focus is NOT in the composer', () => {
    // Starting a recording means clicking the mic BUTTON, so focus sits there,
    // not in the textarea. A textarea-scoped handler never fires, and the
    // panel's "Esc to cancel" hint would be a lie.
    const onVoiceToggle = vi.fn()
    renderWithProviders(<ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, onVoiceToggle: onVoiceToggle }}><ChatInput {...base} /></ComposerVoiceSliceOverride>)
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(onVoiceToggle).toHaveBeenCalledTimes(1)
  })

  it('prefers onVoiceCancel (discard) over onVoiceToggle (commit) when both exist', () => {
    // Esc CANCELS: it must route to the discard path, not the mic-button commit
    // path, so an abandoned dictation is thrown away rather than transcribed.
    const onVoiceToggle = vi.fn()
    const onVoiceCancel = vi.fn()
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, onVoiceToggle: onVoiceToggle, onVoiceCancel: onVoiceCancel }}><ChatInput {...base} /></ComposerVoiceSliceOverride>,
    )
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(onVoiceCancel).toHaveBeenCalledTimes(1)
    expect(onVoiceToggle).not.toHaveBeenCalled()
  })

  it('detaches the listener when recording stops', () => {
    const onVoiceToggle = vi.fn()
    const { rerender } = renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, onVoiceToggle: onVoiceToggle }}><ChatInput {...base} /></ComposerVoiceSliceOverride>,
    )
    rerender(<ComposerVoiceSliceOverride inputProps={{ voiceRecording: false, onVoiceToggle: onVoiceToggle }}><ChatInput {...base} /></ComposerVoiceSliceOverride>)
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(onVoiceToggle).not.toHaveBeenCalled()
  })

  it('does nothing when not recording (Escape keeps its other meanings)', () => {
    const onVoiceToggle = vi.fn()
    renderWithProviders(<ComposerVoiceSliceOverride inputProps={{ voiceRecording: false, onVoiceToggle: onVoiceToggle }}><ChatInput {...base} /></ComposerVoiceSliceOverride>)
    fireEvent.keyDown(document.body, { key: 'Escape' })
    fireEvent.keyDown(screen.getByLabelText('Message input'), { key: 'Escape' })
    expect(onVoiceToggle).not.toHaveBeenCalled()
  })

  it('yields to an open slash menu — that picker owns Escape to close itself', () => {
    const onVoiceToggle = vi.fn()
    renderWithProviders(<ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, onVoiceToggle: onVoiceToggle }}><ChatInput {...base} /></ComposerVoiceSliceOverride>)
    const ta = screen.getByLabelText('Message input')
    // Typing "/" opens the slash menu (setSlashMenuOpen in onChange).
    fireEvent.change(ta, { target: { value: '/' } })
    fireEvent.keyDown(ta, { key: 'Escape' })
    expect(onVoiceToggle).not.toHaveBeenCalled()
  })

  it('lets a DESCENDANT consume Escape first (proves bubble, not capture, phase)', () => {
    // The discriminating test. A descendant that preventDefaults on Escape --
    // what Radix menus/popovers do when they close -- must win. Under CAPTURE
    // registration the document handler runs BEFORE the descendant and would
    // fire, so this test fails if capture is ever reinstated. Note the event is
    // dispatched from inside the component and is NOT pre-cancelled: cancelling
    // it beforehand would make the test pass under either phase.
    const onVoiceToggle = vi.fn()
    renderWithProviders(<ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, onVoiceToggle: onVoiceToggle }}><ChatInput {...base} /></ComposerVoiceSliceOverride>)
    const ta = screen.getByLabelText('Message input')
    const consume = (e: Event) => e.preventDefault()
    ta.addEventListener('keydown', consume)
    try {
      ta.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
      expect(onVoiceToggle).not.toHaveBeenCalled()
    } finally {
      ta.removeEventListener('keydown', consume)
    }
  })

  it('does not let the same Escape reach a window-level handler', () => {
    // SnipOverlay binds a window keydown that cancels the snip and does NOT
    // check defaultPrevented. document bubbles on to window, so without
    // stopPropagation() one Escape would stop recording AND cancel a snip
    // started during recording.
    const onVoiceToggle = vi.fn()
    const windowHandler = vi.fn()
    renderWithProviders(<ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, onVoiceToggle: onVoiceToggle }}><ChatInput {...base} /></ComposerVoiceSliceOverride>)
    window.addEventListener('keydown', windowHandler)
    try {
      document.body.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }),
      )
      expect(onVoiceToggle).toHaveBeenCalledTimes(1)
      expect(windowHandler).not.toHaveBeenCalled()
    } finally {
      window.removeEventListener('keydown', windowHandler)
    }
  })

  it('still fires when nothing consumed Escape', () => {
    const onVoiceToggle = vi.fn()
    renderWithProviders(<ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, onVoiceToggle: onVoiceToggle }}><ChatInput {...base} /></ComposerVoiceSliceOverride>)
    const ev = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    document.body.dispatchEvent(ev)
    expect(onVoiceToggle).toHaveBeenCalledTimes(1)
  })

  it('defers to an open dialog — Modal, CommandPalette and SnipOverlay all bind window Escape', () => {
    // Escape belongs to the topmost dismissible surface. Those overlays own it,
    // so recording defers to them rather than claiming it. All three carry
    // role="dialog", so one presence probe defers to every one of them.
    const onVoiceToggle = vi.fn()
    const dialogHandler = vi.fn()
    renderWithProviders(<ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, onVoiceToggle: onVoiceToggle }}><ChatInput {...base} /></ComposerVoiceSliceOverride>)
    const dialog = document.createElement('div')
    dialog.setAttribute('role', 'dialog')
    document.body.appendChild(dialog)
    window.addEventListener('keydown', dialogHandler)
    try {
      document.body.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }),
      )
      // Recording continues; the dialog's own window handler still gets the key.
      expect(onVoiceToggle).not.toHaveBeenCalled()
      expect(dialogHandler).toHaveBeenCalledTimes(1)
    } finally {
      window.removeEventListener('keydown', dialogHandler)
      dialog.remove()
    }
  })

  it('resumes claiming Escape once the dialog closes', () => {
    const onVoiceToggle = vi.fn()
    renderWithProviders(<ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, onVoiceToggle: onVoiceToggle }}><ChatInput {...base} /></ComposerVoiceSliceOverride>)
    const dialog = document.createElement('div')
    dialog.setAttribute('role', 'dialog')
    document.body.appendChild(dialog)
    document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    expect(onVoiceToggle).not.toHaveBeenCalled()
    dialog.remove()
    document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    expect(onVoiceToggle).toHaveBeenCalledTimes(1)
  })

  it('does not fire without an onVoiceToggle handler', () => {
    renderWithProviders(<ComposerVoiceSliceOverride inputProps={{ voiceRecording: true }}><ChatInput {...base} /></ComposerVoiceSliceOverride>)
    expect(() => fireEvent.keyDown(document.body, { key: 'Escape' })).not.toThrow()
  })
})

describe('ChatInput — send is gated while a batch transcript is pending', () => {
  it('does NOT send on Enter while voiceTranscribing (transcript not landed yet)', () => {
    const onSend = vi.fn()
    renderWithProviders(<ComposerVoiceSliceOverride inputProps={{ voiceTranscribing: true }}><ChatInput {...base} value="foo" connected onSend={onSend} /></ComposerVoiceSliceOverride>)
    fireEvent.keyDown(screen.getByLabelText('Message input'), { key: 'Enter' })
    expect(onSend).not.toHaveBeenCalled()
  })

  it('sends on Enter once transcription has finished', () => {
    const onSend = vi.fn()
    const { rerender } = renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceTranscribing: true }}><ChatInput {...base} value="foo bar" connected onSend={onSend} /></ComposerVoiceSliceOverride>,
    )
    fireEvent.keyDown(screen.getByLabelText('Message input'), { key: 'Enter' })
    expect(onSend).not.toHaveBeenCalled()
    rerender(<ComposerVoiceSliceOverride inputProps={{ voiceTranscribing: false }}><ChatInput {...base} value="foo bar" connected onSend={onSend} /></ComposerVoiceSliceOverride>)
    fireEvent.keyDown(screen.getByLabelText('Message input'), { key: 'Enter' })
    expect(onSend).toHaveBeenCalledTimes(1)
  })

  it('a mic held by another composer reads "in use elsewhere", disabled, and never spins as Transcribing', () => {
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceBusyElsewhere: true, onVoiceToggle: vi.fn() }}><ChatInput {...base} /></ComposerVoiceSliceOverride>,
    )
    const mic = screen.getByRole('button', { name: 'Microphone in use elsewhere' })
    expect(mic).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Transcribing…' })).toBeNull()
    expect(mic.querySelector('.animate-spin')).toBeNull()
  })

  it('a real transcription still wins over the held-elsewhere label', () => {
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceBusyElsewhere: true, voiceTranscribeActive: true, onVoiceToggle: vi.fn() }}><ChatInput {...base} /></ComposerVoiceSliceOverride>,
    )
    expect(screen.getByRole('button', { name: 'Transcribing…' })).toBeDisabled()
  })

  it('says WHY the mic is blocked as visible text, not only a tooltip', () => {
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceBusyElsewhere: true, onVoiceToggle: vi.fn() }}><ChatInput {...base} /></ComposerVoiceSliceOverride>,
    )
    const notice = screen.getByTestId('voice-status-notice')
    expect(notice).toHaveTextContent('Microphone in use elsewhere')
    expect(notice).toHaveAttribute('role', 'status')
  })

  it('names the chat that holds the mic when the slot list knows it', () => {
    // A lone DM thread shows nothing else that is capturing, so the blocked copy
    // has to say which chat to go and end.
    const store = createTestStore({
      dashboard: { slots: [{ key: 'member-kirocrew', title: 'kirocrew', messages: 1, running: false }], unreadSlots: [], refreshTrigger: 0, subagentRunning: {}, subagentDetails: {}, subagentText: {} } as unknown as RootState['dashboard'],
    })
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceBusyElsewhere: true, voiceBusyElsewhereSession: 'member-kirocrew', onVoiceToggle: vi.fn() }}><ChatInput {...base} /></ComposerVoiceSliceOverride>,
      { store },
    )
    expect(screen.getByRole('button', { name: 'Microphone in use in “kirocrew”' })).toBeDisabled()
    expect(screen.getByTestId('voice-status-notice').textContent?.replace(/\u2060/g, '')).toBe('Microphone in use in “kirocrew”')
    // The name is the way there: one click switches to the chat that holds the
    // mic (switchSlot.pending moves activeSlot synchronously).
    fireEvent.click(screen.getByRole('button', { name: '“\u2060kirocrew\u2060”' }))
    expect(store.getState().chat.activeSlot).toBe('member-kirocrew')
  })

  it('names an untitled mic owner "Untitled session", never by its raw key (#23084)', () => {
    // The stored title of an untitled session can equal its key.
    const store = createTestStore({
      dashboard: { slots: [{ key: 'chat-untitled', title: 'chat-untitled', messages: 1, running: false }], unreadSlots: [], refreshTrigger: 0, subagentRunning: {}, subagentDetails: {}, subagentText: {} } as unknown as RootState['dashboard'],
    })
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceBusyElsewhere: true, voiceBusyElsewhereSession: 'chat-untitled', onVoiceToggle: vi.fn() }}><ChatInput {...base} /></ComposerVoiceSliceOverride>,
      { store },
    )
    expect(screen.getByTestId('voice-status-notice').textContent?.replace(/\u2060/g, '')).toBe('Microphone in use in “Untitled session”')
    // The jump to the owning chat still works: the key stays its identity.
    fireEvent.click(screen.getByRole('button', { name: '“\u2060Untitled session\u2060”' }))
    expect(store.getState().chat.activeSlot).toBe('chat-untitled')
  })

  it('falls back to the unnamed copy when the owning session is not a known slot', () => {
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceBusyElsewhere: true, voiceBusyElsewhereSession: 'gone-slot', onVoiceToggle: vi.fn() }}><ChatInput {...base} /></ComposerVoiceSliceOverride>,
    )
    expect(screen.getByRole('button', { name: 'Microphone in use elsewhere' })).toBeDisabled()
  })

  it('announces a held dictation landing in the composer', () => {
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceHeldLanded: true, onVoiceToggle: vi.fn() }}><ChatInput {...base} value="saved while you were away" /></ComposerVoiceSliceOverride>,
    )
    expect(screen.getByTestId('voice-status-notice')).toHaveTextContent('Dictation added to your message')
  })

  it('shows no notice row while idle with nothing to say', () => {
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ onVoiceToggle: vi.fn() }}><ChatInput {...base} /></ComposerVoiceSliceOverride>,
    )
    expect(screen.queryByTestId('voice-status-notice')).toBeNull()
  })
})

describe('ChatInput — muted dictation', () => {
  it('says Muted in the composer too, so the strip and the placeholder agree', () => {
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, voiceMuted: true, onVoiceToggleMute: vi.fn(), voiceDictationPanel: false, voiceSampleRef: sampleRef }}><ChatInput {...base} /></ComposerVoiceSliceOverride>,
    )
    expect(screen.getByPlaceholderText('Muted… click mic to stop')).toBeInTheDocument()
    expect(screen.queryByPlaceholderText('Recording… click mic to stop')).toBeNull()
  })

  it('keeps the recording placeholder while unmuted', () => {
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, voiceMuted: false, onVoiceToggleMute: vi.fn(), voiceDictationPanel: false, voiceSampleRef: sampleRef }}><ChatInput {...base} /></ComposerVoiceSliceOverride>,
    )
    expect(screen.getByPlaceholderText('Recording… click mic to stop')).toBeInTheDocument()
  })
})
