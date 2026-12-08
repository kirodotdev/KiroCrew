import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, fireEvent, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { ComposerVoiceSliceOverride } from '../chat-core/composer/Composer'
import { createAudioSample } from '../hooks/mic'
import { noteEscapeStoppedSpeech } from '../utils/speechStopKey'
import { clickOptimize } from './optimizeRow'

// With the chat side panel open, a bare Escape in the message box closes it as
// the last thing that Escape does
// (docs/decisions/2026-12-03-a-bare-escape-in-the-message-box-closes-the-open-chat-side-panel.md).

// The Lexical composer is a React.lazy chunk, so its first mount can outlast
// findBy's 1000 ms default on a loaded runner.
const LAZY_COMPOSER_MOUNT = { timeout: 5000 }

/** Another collaborator holds the session's typing lease (ChatInput.typingLock.test.tsx). */
const LOCK = { holderName: 'Alice' }

function Host(props: Partial<React.ComponentProps<typeof ChatInput>>) {
  const [value, setValue] = useState(props.value ?? '')
  return <ChatInput onSend={vi.fn()} connected={true} {...props} value={value} onChange={setValue} />
}

const textarea = () => screen.getByRole('textbox') as HTMLTextAreaElement
/** True when nothing claimed the press (fireEvent returns !defaultPrevented). */
const escape = (init: KeyboardEventInit = {}) => fireEvent.keyDown(textarea(), { key: 'Escape', code: 'Escape', ...init })

/** Runs `fn` on every keydown at window capture, before the composer sees it. */
function onWindowCapture(fn: (e: KeyboardEvent) => void) {
  window.addEventListener('keydown', fn, true)
  return () => window.removeEventListener('keydown', fn, true)
}

beforeEach(() => {
  localStorage.clear()
})
afterEach(() => {
  vi.unstubAllGlobals()
  document.querySelectorAll('[data-test-owner]').forEach(el => el.remove())
})

describe('ChatInput: a bare Escape closes the open side panel', () => {
  it('closes the panel and claims the press, keeping the draft', () => {
    const onCloseSidePanel = vi.fn()
    renderWithProviders(<Host value="a draft" onCloseSidePanel={onCloseSidePanel} />)
    expect(escape()).toBe(false)
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
    expect(textarea().value).toBe('a draft')
  })

  it('closes the panel from the rich-text editor too', async () => {
    const onCloseSidePanel = vi.fn()
    renderWithProviders(<Host lexicalComposer onCloseSidePanel={onCloseSidePanel} />)
    const input = await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
    expect(input).toHaveAttribute('data-lexical-composer')
    await act(async () => {})
    fireEvent.keyDown(input, { key: 'Escape', code: 'Escape' })
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
  })

  it('closes the panel from a typing-locked box with no running turn', () => {
    const onCloseSidePanel = vi.fn()
    renderWithProviders(<Host value="a draft" typingLock={LOCK} onCloseSidePanel={onCloseSidePanel} />)
    expect(escape()).toBe(false)
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
    expect(textarea().value).toBe('a draft')
  })

  it('closes the panel from a typing-locked rich-text editor with no running turn', async () => {
    const onCloseSidePanel = vi.fn()
    renderWithProviders(<Host lexicalComposer typingLock={LOCK} onCloseSidePanel={onCloseSidePanel} />)
    const input = await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
    expect(input).toHaveAttribute('data-lexical-composer')
    await act(async () => {})
    // The locked editor is not editable, so Lexical drops the key: the composer's Escape-stack layer answers it.
    expect(fireEvent.keyDown(input, { key: 'Escape', code: 'Escape' })).toBe(false)
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
  })

  it('leaves Escape on Take over beside a typing-locked rich-text editor to that button', async () => {
    const onCloseSidePanel = vi.fn()
    renderWithProviders(<Host lexicalComposer typingLock={{ ...LOCK, onTakeOver: vi.fn() }} onCloseSidePanel={onCloseSidePanel} />)
    const input = await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
    await act(async () => {})
    expect(fireEvent.keyDown(screen.getByRole('button', { name: /take over/i }), { key: 'Escape', code: 'Escape' })).toBe(true)
    expect(onCloseSidePanel).not.toHaveBeenCalled()
    fireEvent.keyDown(input, { key: 'Escape', code: 'Escape' })
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
  })

  it('without the callback a bare Escape claims nothing', () => {
    const onCloseSidePanel = vi.fn()
    const { rerender } = renderWithProviders(<Host value="a draft" onCloseSidePanel={onCloseSidePanel} />)
    expect(escape()).toBe(false)
    rerender(<Host value="a draft" />)
    expect(escape()).toBe(true)
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
    expect(textarea().value).toBe('a draft')
  })

  it('an open trigger picker takes the first Escape; the next closes the panel', () => {
    const onCloseSidePanel = vi.fn()
    renderWithProviders(<Host onCloseSidePanel={onCloseSidePanel} />)
    fireEvent.change(textarea(), { target: { value: '/' } })
    expect(screen.getByRole('listbox')).toBeInTheDocument()
    escape()
    expect(screen.queryByRole('listbox')).toBeNull()
    expect(onCloseSidePanel).not.toHaveBeenCalled()
    escape()
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
  })

  it('a live dictation takes the Escape to discard; once it ends Escape closes the panel', () => {
    const onCloseSidePanel = vi.fn()
    const onVoiceCancel = vi.fn()
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: false, media: q, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
    const voice = (recording: boolean) => (
      <ComposerVoiceSliceOverride inputProps={{ voiceRecording: recording, voiceDictationPanel: recording, voiceSampleRef: { current: createAudioSample() }, voiceDeviceLabel: 'Mic', onVoiceCancel }}>
        <Host onCloseSidePanel={onCloseSidePanel} />
      </ComposerVoiceSliceOverride>
    )
    const { rerender } = renderWithProviders(voice(true))
    escape()
    expect(onVoiceCancel).toHaveBeenCalledTimes(1)
    expect(onCloseSidePanel).not.toHaveBeenCalled()
    rerender(voice(false))
    escape()
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
    expect(onVoiceCancel).toHaveBeenCalledTimes(1)
  })

  it('an in-flight optimize is cancelled instead; the next Escape closes the panel', async () => {
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { cb(0); return 0 })
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (typeof url === 'string' && url.includes('/api/optimizer/optimize')) {
        return new Promise((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
        })
      }
      // Every other read stays pending, so none lands after the test.
      return new Promise(() => {})
    }))
    const onCloseSidePanel = vi.fn()
    renderWithProviders(<Host value="my prompt" onCloseSidePanel={onCloseSidePanel} />)
    clickOptimize()
    await screen.findByRole('button', { name: 'Cancel optimizing' })
    await act(async () => { escape() })
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Cancel optimizing' })).toBeNull())
    expect(onCloseSidePanel).not.toHaveBeenCalled()
    escape()
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
  })

  it('a press that already stopped voice read-back is spent; the next closes the panel', () => {
    const onCloseSidePanel = vi.fn()
    renderWithProviders(<Host onCloseSidePanel={onCloseSidePanel} />)
    const off = onWindowCapture(e => noteEscapeStoppedSpeech(e))
    try { escape() } finally { off() }
    expect(onCloseSidePanel).not.toHaveBeenCalled()
    escape()
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['an open dialog', 'role', 'dialog'],
    ['an Escape owner (the file preview)', 'data-escape-owner', ''],
  ])('%s takes the Escape; once it is gone Escape closes the panel', (_name, attr, value) => {
    const onCloseSidePanel = vi.fn()
    renderWithProviders(<Host onCloseSidePanel={onCloseSidePanel} />)
    const owner = document.createElement('div')
    owner.setAttribute('data-test-owner', '')
    owner.setAttribute(attr, value)
    document.body.appendChild(owner)
    expect(escape()).toBe(true)
    expect(onCloseSidePanel).not.toHaveBeenCalled()
    owner.remove()
    expect(escape()).toBe(false)
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
  })

  it('an IME composition keeps its Escape; a plain one closes the panel', () => {
    const onCloseSidePanel = vi.fn()
    renderWithProviders(<Host onCloseSidePanel={onCloseSidePanel} />)
    escape({ keyCode: 229 })
    escape({ isComposing: true })
    expect(onCloseSidePanel).not.toHaveBeenCalled()
    escape()
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
  })

  it.each(['shiftKey', 'altKey', 'ctrlKey', 'metaKey'])('a %s Escape is not the binding; a bare one is', (mod) => {
    const onCloseSidePanel = vi.fn()
    renderWithProviders(<Host onCloseSidePanel={onCloseSidePanel} />)
    escape({ [mod]: true })
    expect(onCloseSidePanel).not.toHaveBeenCalled()
    escape()
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
  })

  it('a press something already claimed (defaultPrevented) does not close it; an unclaimed one does', () => {
    const onCloseSidePanel = vi.fn()
    renderWithProviders(<Host onCloseSidePanel={onCloseSidePanel} />)
    const off = onWindowCapture(e => e.preventDefault())
    try { escape() } finally { off() }
    expect(onCloseSidePanel).not.toHaveBeenCalled()
    escape()
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
  })

  it('Esc then Tab on a list-only draft still moves focus after the Escape closed the panel', () => {
    const onCloseSidePanel = vi.fn()
    renderWithProviders(<Host onCloseSidePanel={onCloseSidePanel} />)
    fireEvent.change(textarea(), { target: { value: '- item' } })
    textarea().setSelectionRange(6, 6)
    escape()
    expect(onCloseSidePanel).toHaveBeenCalledTimes(1)
    // Tab passes (not prevented, so the browser moves focus) and is not indented.
    expect(fireEvent.keyDown(textarea(), { key: 'Tab', code: 'Tab' })).toBe(true)
    expect(textarea().value).toBe('- item')
  })
})
