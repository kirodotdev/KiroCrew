import { fireEvent, screen, waitFor } from '@testing-library/react'
import { createRef } from 'react'
import { describe, expect, it, vi } from 'vitest'
import ChatInput from '../components/ChatInput'
import { ComposerVoiceSliceOverride } from '../chat-core/composer/Composer'
import { formatToken, type PasteBlock } from '../utils/pasteTokens'
import { renderWithProviders } from './helpers'
import { LAZY_COMPOSER_MOUNT } from './lazyComposerReady'

const paste: PasteBlock = {
  id: 'lexical-seam-paste',
  seq: 1,
  lines: 3,
  content: 'one\ntwo\nthree',
}

const defaultProps = {
  value: '',
  onChange: vi.fn(),
  onSend: vi.fn(),
}

describe('ChatInput Lexical migration seam', () => {
  it('keeps the established textarea path as the default', () => {
    renderWithProviders(<ChatInput {...defaultProps} />)
    const input = screen.getByRole('textbox')
    expect(input.tagName).toBe('TEXTAREA')
    expect(input).not.toHaveAttribute('data-lexical-composer')
  })

  it('renders the feature-contained Lexical composer only when explicitly enabled', async () => {
    renderWithProviders(
      <ChatInput
        {...defaultProps}
        value={formatToken(paste)}
        pasteBlocks={[paste]}
        onPasteBlocksChange={vi.fn()}
        lexicalComposer
      />,
    )
    const chip = await screen.findByTestId('paste-token-1', undefined, LAZY_COMPOSER_MOUNT)
    expect(chip).toHaveTextContent('Paste #1 · 3 lines')
    expect(chip).not.toHaveTextContent('[ Paste')
    const input = screen.getByRole('textbox')
    expect(input.tagName).toBe('DIV')
    expect(input).toHaveAttribute('data-lexical-composer')
  })

  it('focuses Lexical on session switch and the global slash shortcut', async () => {
    const { rerender } = renderWithProviders(
      <ChatInput {...defaultProps} lexicalComposer autoFocusKey="A" />,
    )
    const input = await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
    await waitFor(() => expect(input).toHaveFocus())
    input.blur()
    rerender(<ChatInput {...defaultProps} lexicalComposer autoFocusKey="B" />)
    await waitFor(() => expect(input).toHaveFocus())
    input.blur()
    fireEvent.keyDown(document.body, { key: '/' })
    expect(input).toHaveFocus()
  })

  it('restores a dictation caret through the Lexical selection bridge', async () => {
    const caretRef = createRef<{ start: number; end: number } | null>()
    const pendingRef = createRef<number | null>()
    caretRef.current = { start: 1, end: 1 }
    pendingRef.current = 3
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ voiceCaretRef: caretRef, voicePendingCaretRef: pendingRef }}>
        <ChatInput
          {...defaultProps}
          value="hello"
          lexicalComposer
        />
      </ComposerVoiceSliceOverride>,
    )
    await waitFor(() => expect(pendingRef.current).toBeNull())
    await waitFor(() => expect(caretRef.current).toEqual({ start: 3, end: 3 }))
  })

  it('restores a mid-draft dictation caret in Lexical in the same commit', async () => {
    const caretRef = createRef<{ start: number; end: number } | null>()
    const pendingRef = createRef<number | null>()
    caretRef.current = { start: 2, end: 2 }
    const inputProps = { voiceCaretRef: caretRef, voicePendingCaretRef: pendingRef }
    const view = renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={inputProps}><ChatInput {...defaultProps} value="Hi world" lexicalComposer /></ComposerVoiceSliceOverride>,
    )
    await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
    pendingRef.current = 6
    view.rerender(
      <ComposerVoiceSliceOverride inputProps={inputProps}><ChatInput {...defaultProps} value="Hi foo world" lexicalComposer /></ComposerVoiceSliceOverride>,
    )
    expect(pendingRef.current).toBeNull()
    expect(caretRef.current).toEqual({ start: 6, end: 6 })
  })

  it('rolls back to the production textarea without losing the canonical value', async () => {
    const { rerender } = renderWithProviders(
      <ChatInput {...defaultProps} value="kept draft" lexicalComposer />,
    )
    expect(await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)).toHaveAttribute('data-lexical-composer')
    rerender(<ChatInput {...defaultProps} value="kept draft" lexicalComposer={false} />)
    const textarea = screen.getByRole('textbox')
    expect(textarea.tagName).toBe('TEXTAREA')
    expect(textarea).toHaveValue('kept draft')
  })

  it('sends on Enter while streaming dictation', async () => {
    const onSend = vi.fn()
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{
        voiceRecording: true,
        voiceTransport: 'stream',
        voiceDictationPanel: true,
        voiceSampleRef: { current: { level: 0, onset: 0 } },
      }}>
        <ChatInput {...defaultProps} onSend={onSend} value="live words" lexicalComposer />
      </ComposerVoiceSliceOverride>,
    )
    const input = await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(onSend).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['ctrlKey', { ctrlKey: true }],
    ['metaKey', { metaKey: true }],
  ])('sends on %s+Enter while streaming dictation', async (_name, modifier) => {
    const onSend = vi.fn()
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{
        voiceRecording: true,
        voiceTransport: 'stream',
        voiceDictationPanel: true,
        voiceSampleRef: { current: { level: 0, onset: 0 } },
      }}>
        <ChatInput {...defaultProps} onSend={onSend} value="live words" lexicalComposer />
      </ComposerVoiceSliceOverride>,
    )
    const input = await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
    fireEvent.keyDown(input, { key: 'Enter', ...modifier })
    expect(onSend).toHaveBeenCalledTimes(1)
  })

  it('reports Lexical user input but not a controlled dictation write', async () => {
    const onVoiceUserInput = vi.fn()
    const inputProps = { voiceRecording: true, onVoiceUserInput }
    const view = renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={inputProps}>
        <ChatInput {...defaultProps} value="" lexicalComposer />
      </ComposerVoiceSliceOverride>,
    )
    const root = await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)

    fireEvent.input(root)
    expect(onVoiceUserInput).toHaveBeenCalledTimes(1)
    onVoiceUserInput.mockClear()

    view.rerender(
      <ComposerVoiceSliceOverride inputProps={inputProps}>
        <ChatInput {...defaultProps} value="dictated" lexicalComposer />
      </ComposerVoiceSliceOverride>,
    )
    expect(onVoiceUserInput).not.toHaveBeenCalled()
  })

  it('keeps Lexical editable while streaming dictation runs', async () => {
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{
        voiceRecording: true,
        voiceTransport: 'stream',
        voiceDictationPanel: true,
        voiceSampleRef: { current: { level: 0, onset: 0 } },
      }}>
        <ChatInput {...defaultProps} value="live words" connected lexicalComposer />
      </ComposerVoiceSliceOverride>,
    )
    const root = await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
    await waitFor(() => expect(root.getAttribute('contenteditable')).toBe('true'))
  })
})
