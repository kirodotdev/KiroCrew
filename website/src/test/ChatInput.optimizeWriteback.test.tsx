import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createRef, useState } from 'react'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { clickOptimize } from './optimizeRow'
import { Composer, type ComposerHandle } from '../chat-core/composer/Composer'
import { SlotProvider } from '../providers/SlotContext'

/**
 * The optimizer's write-back (`setTextUndoable`) is the sibling of the paste
 * path fixed in #6657, and it fails by the identical route: it drives the
 * textarea through `document.execCommand('insertText')` and trusts the call.
 *
 * That call is not trustworthy. It is missing on some engines, and iOS
 * Safari's native handling reports success on a <textarea> while leaving the
 * field untouched. Here the whole field has already been `select()`ed and the
 * readOnly overlay has already cleared, so a failure that goes unverified puts
 * the user's ORIGINAL prompt back on screen with the optimizer's result
 * discarded and nothing logged — visually identical to a successful optimize
 * that changed nothing.
 */

const OPTIMIZED = 'a much better prompt'
const ORIGINAL = 'my prompt'

const stubOptimizer = (optimized: string | null = OPTIMIZED) =>
  vi.fn((url: string) => {
    if (typeof url === 'string' && url.includes('/api/optimizer/optimize')) {
      return Promise.resolve({
        ok: true,
        json: async () => ({ changed: optimized !== null, optimized }),
      })
    }
    // Any other app fetch (e.g. the slash-command list) gets a benign shape.
    return Promise.resolve({ ok: true, json: async () => [] })
  })

const setExecCommand = (impl: (...a: unknown[]) => boolean) => {
  ;(document as unknown as { execCommand: (...a: unknown[]) => boolean }).execCommand = impl
}

describe('ChatInput optimize: the write-back is verified against the DOM', () => {
  beforeEach(() => {
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
      cb(0)
      return 0
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    delete (document as unknown as { execCommand?: unknown }).execCommand
  })

  it('lands the optimized prompt when execCommand reports success but inserts NOTHING', async () => {
    // The regression: `optimizing` has already cleared and the textarea is
    // writable again, so trusting the boolean loses the optimizer's result
    // with no error and no visible trace.
    const onChange = vi.fn()
    vi.stubGlobal('fetch', stubOptimizer())
    setExecCommand(vi.fn(() => true)) // claims success, leaves the field alone

    renderWithProviders(
      <ChatInput value={ORIGINAL} onChange={onChange} onSend={vi.fn()} connected={true} />,
    )
    clickOptimize()

    await waitFor(() => expect(onChange).toHaveBeenCalledWith(OPTIMIZED))
  })

  it('lands the optimized prompt when execCommand is absent entirely', async () => {
    const onChange = vi.fn()
    vi.stubGlobal('fetch', stubOptimizer())
    delete (document as unknown as { execCommand?: unknown }).execCommand

    renderWithProviders(
      <ChatInput value={ORIGINAL} onChange={onChange} onSend={vi.fn()} connected={true} />,
    )
    clickOptimize()

    await waitFor(() => expect(onChange).toHaveBeenCalledWith(OPTIMIZED))
  })

  it('lands the optimized prompt when execCommand throws', async () => {
    const onChange = vi.fn()
    vi.stubGlobal('fetch', stubOptimizer())
    setExecCommand(
      vi.fn(() => {
        throw new Error('execCommand is not supported in this context')
      }),
    )

    renderWithProviders(
      <ChatInput value={ORIGINAL} onChange={onChange} onSend={vi.fn()} connected={true} />,
    )
    clickOptimize()

    await waitFor(() => expect(onChange).toHaveBeenCalledWith(OPTIMIZED))
  })

  it('keeps the native input pipeline when execCommand verifiably inserted', async () => {
    // The DOM read-back must not turn every optimize into a controlled splice:
    // when the native insert really happened, the textarea's own onChange has
    // already reported that string and the component leaves the caret alone.
    const onChange = vi.fn()
    vi.stubGlobal('fetch', stubOptimizer())
    const setSelectionRange = vi.fn()
    const exec = vi.fn((_cmd: unknown, _ui: unknown, text: unknown) => {
      const ta = screen.getByRole('textbox') as HTMLTextAreaElement
      ta.value = String(text)
      ta.setSelectionRange = setSelectionRange
      return true
    })
    setExecCommand(exec)

    renderWithProviders(
      <ChatInput value={ORIGINAL} onChange={onChange} onSend={vi.fn()} connected={true} />,
    )
    clickOptimize()

    await waitFor(() => expect(exec).toHaveBeenCalledWith('insertText', false, OPTIMIZED))
    // The native path owns the caret; the fallback's repositioning must not run.
    expect(setSelectionRange).not.toHaveBeenCalled()
  })

  it('never leaves the optimized prompt on record as typing, though the browser reports it so', async () => {
    vi.stubGlobal('fetch', stubOptimizer())
    const box = () => screen.getByRole('textbox') as HTMLTextAreaElement
    setExecCommand((_cmd, _ui, text) => {
      fireEvent.input(box(), { target: { value: String(text) }, inputType: 'insertText' })
      return true
    })
    const handle = createRef<ComposerHandle>()
    const Host = () => {
      const [value, setValue] = useState('')
      return (
        <SlotProvider slotId="chat-a">
          <Composer ref={handle} slotKey="chat-a" value={value} onChange={setValue} capabilities={{ voice: false }}>
            <ChatInput value={value} onChange={setValue} onSend={vi.fn()} connected={true} />
          </Composer>
        </SlotProvider>
      )
    }
    renderWithProviders(<Host />)
    fireEvent.input(box(), { target: { value: ORIGINAL }, inputType: 'insertText' })
    expect(handle.current!.typedText(ORIGINAL)).toBe(ORIGINAL)
    clickOptimize()
    await waitFor(() => expect(box().value).toBe(OPTIMIZED))
    expect(handle.current!.typedText(OPTIMIZED)).toBeUndefined()
  })

  it('lands the optimized prompt when the native insert emits no input event', async () => {
    // The narrow arm between the two above: `execCommand` really did mutate the
    // textarea, so the DOM read-back verifies, but the engine emitted no
    // `input` event — React's synthetic onChange never ran and the controlled
    // value is still the ORIGINAL. Returning early on the strength of the DOM
    // alone leaves the next render free to restore that stale prop over the
    // optimizer's result. Reconciling unconditionally, the way the paste
    // sibling already does, is what makes the DOM read-back load-bearing.
    const onChange = vi.fn()
    vi.stubGlobal('fetch', stubOptimizer())
    setExecCommand(
      vi.fn((_cmd: unknown, _ui: unknown, text: unknown) => {
        const ta = screen.getByRole('textbox') as HTMLTextAreaElement
        ta.value = String(text) // mutates the field, dispatches nothing
        return true
      }),
    )

    renderWithProviders(
      <ChatInput value={ORIGINAL} onChange={onChange} onSend={vi.fn()} connected={true} />,
    )
    clickOptimize()

    await waitFor(() => expect(onChange).toHaveBeenCalledWith(OPTIMIZED))
  })

  it('restores the trimmed prompt when the optimizer request fails', async () => {
    // Same silent-loss shape on the error path: onError writes the original
    // back through setTextUndoable, and it writes the TRIMMED prompt — the one
    // that was actually sent — so this is a real change to reconcile, not a
    // no-op. (When the draft needs no trimming the DOM already holds the target
    // text and the read-back correctly reports nothing to do.)
    const onChange = vi.fn()
    vi.stubGlobal(
      'fetch',
      vi.fn((url: string) => {
        if (typeof url === 'string' && url.includes('/api/optimizer/optimize')) {
          return Promise.resolve({ ok: false, json: async () => ({}) })
        }
        return Promise.resolve({ ok: true, json: async () => [] })
      }),
    )
    setExecCommand(vi.fn(() => true)) // claims success, leaves the field alone
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})

    renderWithProviders(
      <ChatInput value={`${ORIGINAL}   `} onChange={onChange} onSend={vi.fn()} connected={true} />,
    )
    clickOptimize()

    await waitFor(() => expect(onChange).toHaveBeenCalledWith(ORIGINAL))
    warn.mockRestore()
  })
})

/**
 * A folder chip is derived from its `@rel/` token in the draft in every
 * composer, including the ones that pass no `optimizerMentionGuard` (a split
 * pane). So the optimizer itself refuses a rewrite whose folder tokens are not
 * exactly the draft's, and the draft stays as the user wrote it.
 */
describe('ChatInput optimize: folder mentions survive without a host guard', () => {
  const FOLDER_DRAFT = 'please review @src/utils/ for the bug'

  beforeEach(() => {
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
      cb(0)
      return 0
    })
    delete (document as unknown as { execCommand?: unknown }).execCommand
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it.each([
    ['turns the folder mention into prose', 'Review the utils folder and fix the bug.'],
    ['breaks the folder token boundary', 'Fix the bug in @src/utils/.'],
    ['adds a folder mention', 'Review @src/utils/ and @src/lib/ for the bug.'],
  ])('refuses a rewrite that %s', async (_case, rewrite) => {
    const onChange = vi.fn()
    vi.stubGlobal('fetch', stubOptimizer(rewrite))
    // Trailing spaces make the refused path write the trimmed draft back,
    // which is the signal that the optimize has settled.
    renderWithProviders(
      <ChatInput value={`${FOLDER_DRAFT}   `} onChange={onChange} onSend={vi.fn()} connected={true} />,
    )
    clickOptimize()

    await waitFor(() => expect(onChange).toHaveBeenCalledWith(FOLDER_DRAFT))
    expect(onChange).not.toHaveBeenCalledWith(rewrite)
  })

  it('applies a rewrite that keeps the folder mention', async () => {
    const onChange = vi.fn()
    const rewrite = 'Review @src/utils/ and fix the bug.'
    vi.stubGlobal('fetch', stubOptimizer(rewrite))
    renderWithProviders(
      <ChatInput value={FOLDER_DRAFT} onChange={onChange} onSend={vi.fn()} connected={true} />,
    )
    clickOptimize()

    await waitFor(() => expect(onChange).toHaveBeenCalledWith(rewrite))
  })
})
