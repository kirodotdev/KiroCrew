import { act, fireEvent, screen } from '@testing-library/react'
import { useRef, useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ChatInput from '../components/ChatInput'
import { ComposerVoiceSliceOverride } from '../chat-core/composer/Composer'
import { renderWithProviders } from './helpers'
import { LAZY_COMPOSER_MOUNT } from './lazyComposerReady'

/**
 * The composer reports an open IME composition to dictation, which holds its
 * writes until the composition has committed. Both editors report through the
 * one tracker on the composer container.
 */

type Spy = ReturnType<typeof vi.fn<(composing: boolean) => void>>
type CheckSpy = ReturnType<typeof vi.fn<(check: (() => boolean) | null) => void>>

function mount({ lexical = false, initial = 'draft' }: { lexical?: boolean; initial?: string } = {}) {
  const onVoiceComposing: Spy = vi.fn()
  const onVoiceCompositionCheck: CheckSpy = vi.fn()
  const committed = { current: initial }
  let setValue: (next: string) => void = () => {}
  let bumpSend: () => void = () => {}
  function Host() {
    const [value, set] = useState(initial)
    // A new `onSend` identity per draft, the way `useOptimizeBeforeSend` keys it.
    const [sendRev, setSendRev] = useState(0)
    const sends = useRef(new Map<number, () => void>())
    if (!sends.current.has(sendRev)) sends.current.set(sendRev, () => {})
    committed.current = value
    setValue = set
    bumpSend = () => setSendRev(r => r + 1)
    return (
      <ComposerVoiceSliceOverride inputProps={inputProps}>
        <ChatInput value={value} onChange={set} onSend={sends.current.get(sendRev)!} lexicalComposer={lexical} />
      </ComposerVoiceSliceOverride>
    )
  }
  const inputProps = { onVoiceComposing, onVoiceCompositionCheck }
  const view = renderWithProviders(<Host />)
  return {
    onVoiceComposing,
    onVoiceCompositionCheck,
    committed,
    view,
    commit: (next: string) => act(() => { setValue(next); bumpSend() }),
  }
}

afterEach(() => { vi.useRealTimers() })

describe('ChatInput — reporting an IME composition to dictation', () => {
  it('reports the textarea composition over only after its final input commits', () => {
    const t = mount()
    const textarea = screen.getByRole('textbox')
    vi.useFakeTimers()
    let committedAtRelease: string | null = null
    t.onVoiceComposing.mockImplementation(composing => { if (!composing) committedAtRelease = t.committed.current })
    fireEvent.compositionStart(textarea)
    expect(t.onVoiceComposing.mock.calls).toEqual([[true]])
    fireEvent.compositionEnd(textarea, { data: '日本' })
    fireEvent.change(textarea, { target: { value: 'draft日本' } })
    expect(t.onVoiceComposing.mock.calls).toEqual([[true]])
    act(() => { vi.runAllTimers() })
    expect(t.onVoiceComposing.mock.calls).toEqual([[true], [false]])
    expect(committedAtRelease).toBe('draft日本')
  })

  it('keeps a Lexical composition open across a draft change mid-composition', async () => {
    const t = mount({ lexical: true })
    const root = await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
    vi.useFakeTimers()
    fireEvent.compositionStart(root)
    t.commit('draftに')
    t.commit('draft日本')
    act(() => { vi.runAllTimers() })
    expect(t.onVoiceComposing.mock.calls).toEqual([[true]])
    fireEvent.compositionEnd(root, { data: '日本' })
    act(() => { vi.runAllTimers() })
    expect(t.onVoiceComposing.mock.calls).toEqual([[true], [false]])
  })

  it('reports a Lexical composition over only after its final input commits', async () => {
    const t = mount({ lexical: true })
    const root = await screen.findByRole('textbox', undefined, LAZY_COMPOSER_MOUNT)
    vi.useFakeTimers()
    let committedAtRelease: string | null = null
    t.onVoiceComposing.mockImplementation(composing => { if (!composing) committedAtRelease = t.committed.current })
    fireEvent.compositionStart(root)
    fireEvent.compositionEnd(root, { data: '日本' })
    fireEvent.input(root)
    t.commit('draft日本')
    expect(t.onVoiceComposing.mock.calls).toEqual([[true]])
    act(() => { vi.runAllTimers() })
    expect(t.onVoiceComposing.mock.calls).toEqual([[true], [false]])
    expect(committedAtRelease).toBe('draft日本')
  })

  it('keeps holding when a new composition starts before the release', () => {
    const t = mount()
    const textarea = screen.getByRole('textbox')
    vi.useFakeTimers()
    fireEvent.compositionStart(textarea)
    fireEvent.compositionEnd(textarea)
    fireEvent.compositionStart(textarea)
    act(() => { vi.runAllTimers() })
    expect(t.onVoiceComposing.mock.calls).toEqual([[true]])
  })

  it('releases an abandoned composition when focus leaves the editor', () => {
    const t = mount()
    const textarea = screen.getByRole('textbox')
    vi.useFakeTimers()
    fireEvent.compositionStart(textarea)
    fireEvent.blur(textarea)
    act(() => { vi.runAllTimers() })
    expect(t.onVoiceComposing.mock.calls).toEqual([[true], [false]])
  })

  it('reports a replaced composing editor as inactive', () => {
    const t = mount()
    const textarea = screen.getByRole('textbox')
    textarea.focus()
    fireEvent.compositionStart(textarea)
    const check = t.onVoiceCompositionCheck.mock.calls.at(-1)?.[0]
    expect(check?.()).toBe(true)

    textarea.remove()
    expect(check?.()).toBe(false)
  })

  it('releases an open composition once when the composer unmounts', () => {
    const t = mount()
    const textarea = screen.getByRole('textbox')
    vi.useFakeTimers()
    fireEvent.compositionStart(textarea)
    t.view.unmount()
    expect(t.onVoiceComposing.mock.calls).toEqual([[true], [false]])
    act(() => { vi.runAllTimers() })
    expect(t.onVoiceComposing.mock.calls).toEqual([[true], [false]])
  })

  it('ignores a composition in a field that is not the message editor', () => {
    const t = mount()
    const field = document.createElement('input')
    screen.getByTestId('input-wrapper').appendChild(field)
    fireEvent.compositionStart(field)
    fireEvent.compositionEnd(field)
    expect(t.onVoiceComposing).not.toHaveBeenCalled()
    field.remove()
  })
})
