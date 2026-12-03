/**
 * Note chips (`<!-- option-action:note=… -->`) in the follow-up bar.
 *
 * A note chip, like the close chip, has exactly ONE click entry point: `onNote`. It must
 * reach none of a content chip's text routes (`onSelect`, the double-click `onSend`, the
 * `▲` segment), and one offer posts at most one note at a time.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import FollowUpBar, { FOLLOWUP_CHIP_DEBOUNCE_MS } from '../components/FollowUpBar'

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

const noteChips = () => Array.from(document.querySelectorAll<HTMLElement>('[data-option-action="note"]'))
const noteChip = (label: string) => screen.getByRole('button', { name: new RegExp(label) })

/** A promise and the handles that settle it, so a test controls when the post answers. */
function deferred() {
  let resolve!: () => void
  let reject!: (e: Error) => void
  const promise = new Promise<void>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

describe('FollowUpBar note chips', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it.each(['multiline', 'scroll'] as const)('renders after every content chip and before the close — %s', layout => {
    render(
      <FollowUpBar layout={layout} options={['Alpha', 'Beta']} picked={new Set()} onSelect={() => {}}
        notes={['Wait for CI', 'Ping me later']} onNote={() => Promise.resolve()}
        action={{ label: 'Done' }} onAction={() => {}} />,
    )
    const order = Array.from(document.querySelectorAll('button'))
      .map(b => b.getAttribute('data-option-action') ?? b.textContent ?? '')
      .filter(t => /Alpha|Beta|note|close/.test(t))
    // One note and the close: the action group never holds more than two buttons.
    expect(order).toEqual(['Alpha', 'Beta', 'note', 'close'])
    expect(noteChips().map(c => c.textContent)).toEqual(['Add to chat as a note: Wait for CI'])
  })

  it('renders one note chip however many labels it is handed', () => {
    render(<FollowUpBar options={[]} picked={new Set()} onSelect={() => {}} notes={['Wait a', 'Wait b', 'Wait c']} onNote={() => Promise.resolve()}
      action={{ label: 'Done' }} onAction={() => {}} />)
    expect(noteChips().map(c => c.textContent)).toEqual(['Add to chat as a note: Wait a'])
  })

  it('renders a notes-only row', () => {
    render(<FollowUpBar options={[]} picked={new Set()} onSelect={() => {}} notes={['Wait for CI']} onNote={() => Promise.resolve()} />)
    expect(noteChips()).toHaveLength(1)
  })

  it('renders no note chip without onNote', () => {
    render(<FollowUpBar options={['Alpha']} picked={new Set()} onSelect={() => {}} notes={['Wait for CI']} />)
    expect(noteChips()).toHaveLength(0)
  })

  it('a click reaches onNote and no text route, past the debounce and on a double click', () => {
    const onNote = vi.fn(() => Promise.resolve())
    const onSelect = vi.fn()
    const onSend = vi.fn()
    render(<FollowUpBar options={['Alpha']} picked={new Set()} onSelect={onSelect} onSend={onSend} quickSend notes={['Wait for CI']} onNote={onNote} />)
    fireEvent.click(noteChip('Wait for CI'))
    fireEvent.doubleClick(noteChip('Wait for CI'))
    act(() => { vi.advanceTimersByTime(FOLLOWUP_CHIP_DEBOUNCE_MS * 3) })
    expect(onNote).toHaveBeenCalledWith('Wait for CI')
    expect(onSelect).not.toHaveBeenCalled()
    expect(onSend).not.toHaveBeenCalled()
    expect(screen.queryAllByRole('button', { name: /^Send now:.*Wait for CI/ })).toHaveLength(0)
  })

  it('CONTROL: a double click on a content chip does send', () => {
    const onSend = vi.fn()
    render(<FollowUpBar options={['Alpha']} picked={new Set()} onSelect={() => {}} onSend={onSend} notes={['Wait for CI']} onNote={() => Promise.resolve()} />)
    fireEvent.doubleClick(screen.getByRole('button', { name: 'Alpha' }))
    act(() => { vi.advanceTimersByTime(FOLLOWUP_CHIP_DEBOUNCE_MS + 50) })
    expect(onSend).toHaveBeenCalledTimes(1)
  })

  it('posts one note at a time: a second click while one is in flight posts nothing', async () => {
    const post = deferred()
    const onNote = vi.fn(() => post.promise)
    render(<FollowUpBar options={[]} picked={new Set()} onSelect={() => {}} notes={['Wait for CI']} onNote={onNote} />)
    fireEvent.click(noteChip('Wait for CI'))
    fireEvent.click(noteChip('Wait for CI'))
    expect(onNote).toHaveBeenCalledTimes(1)
    expect(noteChip('Wait for CI')).toHaveAttribute('aria-busy', 'true')
    expect(noteChip('Wait for CI')).toHaveAttribute('aria-disabled', 'true')
    await act(async () => { post.resolve(); await post.promise })
    expect(noteChip('Wait for CI')).not.toHaveAttribute('aria-busy')
  })

  it('a failed note shows its error and leaves every chip live again', async () => {
    const post = deferred()
    const onNote = vi.fn(() => post.promise)
    render(<FollowUpBar options={[]} picked={new Set()} onSelect={() => {}} notes={['Wait for CI']} onNote={onNote} />)
    fireEvent.click(noteChip('Wait for CI'))
    await act(async () => { post.reject(new Error('503')); await post.promise.catch(() => {}) })
    expect(screen.getByText('The note was not saved. Try again.')).toBeInTheDocument()
    // The notice offers no hand-off: navigating to the agent would drop an unsent message quote.
    expect(screen.queryByRole('button', { name: /Ask the agent/ })).toBeNull()
    fireEvent.click(noteChip('Wait for CI'))
    expect(onNote).toHaveBeenCalledTimes(2)
  })

  it('a newer offer starts with no error and no note in flight', async () => {
    const post = deferred()
    const props = { options: [] as string[], picked: new Set<string>(), onSelect: () => {}, notes: ['Wait for CI'], onNote: () => post.promise }
    const { rerender } = render(<FollowUpBar {...props} sourceKey="row-1" />)
    fireEvent.click(noteChip('Wait for CI'))
    await act(async () => { post.reject(new Error('503')); await post.promise.catch(() => {}) })
    expect(screen.queryByText('The note was not saved. Try again.')).not.toBeNull()
    rerender(<FollowUpBar {...props} sourceKey="row-2" />)
    expect(screen.queryByText('The note was not saved. Try again.')).toBeNull()
  })
})
