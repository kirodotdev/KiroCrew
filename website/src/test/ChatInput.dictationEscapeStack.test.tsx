import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { ComposerVoiceSliceOverride } from '../chat-core/composer/Composer'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { useEscapeLayerAfterHandlers } from '../hooks/useEscapeLayerAfterHandlers'

/* Escape discards a dictation through the Escape stack (issue #25202): the
 * composer answers before a docked panel or a session view under it, and an
 * open picker or an IME composition keeps the press, so nothing under the
 * composer acts on it either. */

const base = { value: '', onChange: vi.fn(), onSend: vi.fn() }

beforeEach(() => {
  vi.restoreAllMocks()
  localStorage.clear()
  vi.stubGlobal('matchMedia', (q: string) => ({ matches: false, media: q, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
})

/** A docked side panel (the artifact preview): it takes any press it is asked. */
function DockedPanel({ onClose }: { onClose: () => void }) {
  useEscapeLayer(true, () => { onClose(); return 'take' }, ESCAPE_PRIORITY.panel)
  return null
}

/** A view that closes on an Escape after the composer's own (the Bot sessions
 *  tab, the artifact editor): an after-handlers layer at composer - 1. */
function AfterComposer({ onBack }: { onBack: () => void }) {
  useEscapeLayerAfterHandlers(true, () => 'act', () => onBack(), { priority: ESCAPE_PRIORITY.composer - 1 })
  return null
}

function recording(onVoiceCancel: () => void, below: React.ReactNode) {
  return renderWithProviders(
    <>
      {below}
      <ComposerVoiceSliceOverride inputProps={{ voiceRecording: true, onVoiceCancel, onVoiceToggle: vi.fn() }}><ChatInput {...base} /></ComposerVoiceSliceOverride>
    </>,
  )
}

const escape = (target: EventTarget, init: KeyboardEventInit = {}) =>
  target.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true, ...init }))

describe('ChatInput: dictation Escape on the stack', () => {
  it('discards the dictation and leaves a docked panel open', () => {
    const onVoiceCancel = vi.fn()
    const onClose = vi.fn()
    recording(onVoiceCancel, <DockedPanel onClose={onClose} />)
    escape(document.body)
    expect(onVoiceCancel).toHaveBeenCalledTimes(1)
    expect(onClose).not.toHaveBeenCalled()
  })

  it('a second Escape, with no dictation left, closes the docked panel', () => {
    const onVoiceCancel = vi.fn()
    const onClose = vi.fn()
    const { rerender } = recording(onVoiceCancel, <DockedPanel onClose={onClose} />)
    escape(document.body)
    rerender(
      <>
        <DockedPanel onClose={onClose} />
        <ComposerVoiceSliceOverride inputProps={{ voiceRecording: false, onVoiceCancel, onVoiceToggle: vi.fn() }}><ChatInput {...base} /></ComposerVoiceSliceOverride>
      </>,
    )
    escape(document.body)
    expect(onVoiceCancel).toHaveBeenCalledTimes(1)
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('leaves an IME composition alone, and nothing under the composer acts', () => {
    const onVoiceCancel = vi.fn()
    const onClose = vi.fn()
    recording(onVoiceCancel, <DockedPanel onClose={onClose} />)
    escape(document.body, { isComposing: true })
    expect(onVoiceCancel).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('an open slash menu keeps the press: no discard, and the view under it stays', () => {
    const onVoiceCancel = vi.fn()
    const onBack = vi.fn()
    recording(onVoiceCancel, <AfterComposer onBack={onBack} />)
    const ta = screen.getByLabelText('Message input')
    fireEvent.change(ta, { target: { value: '/' } })
    escape(ta)
    expect(onVoiceCancel).not.toHaveBeenCalled()
    expect(onBack).not.toHaveBeenCalled()
  })

  it('a view that closes after the composer is not asked about the discarding press', () => {
    const onVoiceCancel = vi.fn()
    const onBack = vi.fn()
    recording(onVoiceCancel, <AfterComposer onBack={onBack} />)
    escape(document.body)
    expect(onVoiceCancel).toHaveBeenCalledTimes(1)
    expect(onBack).not.toHaveBeenCalled()
  })
})
