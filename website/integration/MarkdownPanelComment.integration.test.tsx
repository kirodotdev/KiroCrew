/**
 * Integration tests for MarkdownPanel comment/copy selection flow.
 * Tests the interaction between SelectionToolbar's type-first composer and the
 * panel's pending-comment list.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { IS_MAC } from '../src/hooks/useKeyboardShortcuts'
import { LocalOverlayRoot } from '../src/components/overlayRoot'

// happy-dom has no layout, so the submit chord's hit test of its list is
// stubbed: on screen, unless a test draws something over the list.
vi.mock('../src/hooks/paneVisibility', async importOriginal => ({ ...(await importOriginal<typeof import('../src/hooks/paneVisibility')>()), elementOnScreen: vi.fn(() => true) }))

// Mock framer-motion (SelectionToolbar uses it)
vi.mock('framer-motion', () => ({
  AnimatePresence: ({ children }: any) => children,
  motion: { div: ({ children, ...props }: any) => <div {...props}>{children}</div> },
}))

// Mock monaco editor (heavy dependency)
vi.mock('@monaco-editor/react', () => ({ default: () => <div data-testid="monaco" /> }))

// Mock useFileWatch (requires backend)
vi.mock('../src/hooks/useFileWatch', () => ({
  useFileWatch: () => ({ status: 'closed' }),
}))

// CSS Custom Highlight API stub. MarkdownPanel captures these at module load,
// so the component is imported dynamically after the globals are installed.
const highlightRegistry = new Map<string, Range[]>()
class StubHighlight {
  readonly ranges: Range[]
  constructor(...ranges: Range[]) { this.ranges = ranges }
}
vi.stubGlobal('Highlight', StubHighlight)
vi.stubGlobal('CSS', {
  highlights: {
    set: (name: string, hl: StubHighlight) => { highlightRegistry.set(name, hl.ranges) },
    delete: (name: string) => highlightRegistry.delete(name),
  },
  escape: (s: string) => s,
  supports: () => false,
})

const { default: MarkdownPanel } = await import('../src/components/MarkdownPanel')

// Mock clipboard
const writeText = vi.fn().mockResolvedValue(undefined)
Object.defineProperty(navigator, 'clipboard', {
  value: { writeText },
  writable: true,
  configurable: true,
})

// jsdom doesn't implement Range.getBoundingClientRect
if (!Range.prototype.getBoundingClientRect) {
  Range.prototype.getBoundingClientRect = function () {
    return new DOMRect(10, 10, 100, 20)
  }
}

function mockSelectionInContainer(container: HTMLElement, text: string) {
  // Find the first text node that contains our target text
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT)
  let node: Node | null
  while ((node = walker.nextNode())) {
    const idx = (node as Text).data.indexOf(text)
    if (idx >= 0) {
      const range = document.createRange()
      range.setStart(node, idx)
      range.setEnd(node, idx + text.length)
      const sel = window.getSelection()!
      sel.removeAllRanges()
      sel.addRange(range)
      return
    }
  }
}

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
function Providers({ children }: { children: React.ReactNode }) {
  return (
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  )
}

const defaultProps = {
  filePath: '/tmp/test.md',
  content: '# Hello\n\nThis is a test paragraph with some text.',
  onContentChange: vi.fn(),
  onSave: vi.fn().mockResolvedValue(undefined),
  onClose: vi.fn(),
  onSubmitComments: vi.fn(),
}

describe('MarkdownPanel comment/copy flow', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    writeText.mockClear()
    defaultProps.onSubmitComments.mockClear()
    defaultProps.onClose.mockClear()
    highlightRegistry.clear()
    // `userEvent.setup()` swaps in a clipboard of its own, which would
    // outlive the test that called it.
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, writable: true, configurable: true })
    localStorage.setItem('kirocrew:comment-hint-dismissed', '1')
  })
  afterEach(() => {
    vi.useRealTimers()
    window.getSelection()?.removeAllRanges()
  })

  it('opens the annotation input, with Copy beside it, when text is selected', () => {
    render(<Providers><MarkdownPanel {...defaultProps} /></Providers>)
    const preview = document.querySelector('.msg-content')!
    mockSelectionInContainer(preview as HTMLElement, 'test paragraph')
    fireEvent.mouseUp(document, { clientX: 100, clientY: 80 })
    act(() => { vi.advanceTimersByTime(60) })

    // Type-first: the input is there without a Comment button to click.
    expect(screen.getByPlaceholderText('Write a comment…')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Comment' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Copy' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Add comment' })).toBeDisabled()
  })

  it('only shows Copy button, and no input, when onSubmitComments is not provided', () => {
    render(<Providers><MarkdownPanel {...defaultProps} onSubmitComments={undefined} /></Providers>)
    const preview = document.querySelector('.msg-content')!
    mockSelectionInContainer(preview as HTMLElement, 'test paragraph')
    fireEvent.mouseUp(document, { clientX: 100, clientY: 80 })
    act(() => { vi.advanceTimersByTime(60) })

    expect(screen.queryByPlaceholderText('Write a comment…')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Comment' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Copy' })).toBeInTheDocument()
  })

  it('copies text to clipboard when Copy is clicked', async () => {
    render(<Providers><MarkdownPanel {...defaultProps} /></Providers>)
    const preview = document.querySelector('.msg-content')!
    mockSelectionInContainer(preview as HTMLElement, 'test paragraph')
    fireEvent.mouseUp(document, { clientX: 100, clientY: 80 })
    act(() => { vi.advanceTimersByTime(60) })

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Copy' }))
    })
    expect(writeText).toHaveBeenCalledWith('test paragraph')
  })

  it('highlights the selection while the input is open', () => {
    render(<Providers><MarkdownPanel {...defaultProps} /></Providers>)
    const preview = document.querySelector('.msg-content')!
    mockSelectionInContainer(preview as HTMLElement, 'test paragraph')
    fireEvent.mouseUp(document, { clientX: 100, clientY: 80 })
    act(() => { vi.advanceTimersByTime(60) })

    expect(screen.getByPlaceholderText('Write a comment…')).toBeInTheDocument()
    expect(highlightRegistry.get('mc-annotate')?.[0]?.toString()).toBe('test paragraph')
    expect(preview.querySelector('mark')).toBeNull()
  })

  it('adds comment and shows pending list after submitting comment text', async () => {
    vi.useRealTimers()
    render(<Providers><MarkdownPanel {...defaultProps} /></Providers>)
    const preview = document.querySelector('.msg-content')!
    mockSelectionInContainer(preview as HTMLElement, 'test paragraph')
    fireEvent.mouseUp(document, { clientX: 100, clientY: 80 })

    await waitFor(() => {
      expect(screen.getByPlaceholderText('Write a comment…')).toBeInTheDocument()
    })

    fireEvent.change(screen.getByPlaceholderText('Write a comment…'), { target: { value: 'Fix this section' } })
    fireEvent.keyDown(screen.getByPlaceholderText('Write a comment…'), { key: 'Enter' })
    await waitFor(() => {
      expect(screen.getByText('1 comment pending')).toBeInTheDocument()
    })
    // The paint-only highlight is lifted once the comment is recorded.
    expect(highlightRegistry.has('mc-annotate')).toBe(false)
    expect(preview.querySelector('mark')).toBeNull()
  })

  it('submits all comments to chat when Submit All is clicked', async () => {
    vi.useRealTimers()
    const user = userEvent.setup()
    render(<Providers><MarkdownPanel {...defaultProps} /></Providers>)
    const preview = document.querySelector('.msg-content')!
    mockSelectionInContainer(preview as HTMLElement, 'test paragraph')
    fireEvent.mouseUp(document, { clientX: 100, clientY: 80 })

    await waitFor(() => {
      expect(screen.getByPlaceholderText('Write a comment…')).toBeInTheDocument()
    })

    fireEvent.change(screen.getByPlaceholderText('Write a comment…'), { target: { value: 'Needs revision' } })
    fireEvent.keyDown(screen.getByPlaceholderText('Write a comment…'), { key: 'Enter' })
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /submit all/i })).toBeInTheDocument()
    })

    await user.click(screen.getByRole('button', { name: /submit all/i }))
    expect(defaultProps.onSubmitComments).toHaveBeenCalledWith(
      expect.stringContaining('test paragraph'),
      1  // count: 1 comment in the batch
    )
  })

  // Opens the comment box over a passage of the preview.
  async function openCommentBox(passage = 'test paragraph') {
    const preview = document.querySelector('.msg-content')!
    mockSelectionInContainer(preview as HTMLElement, passage)
    fireEvent.mouseUp(document, { clientX: 100, clientY: 80 })
    await waitFor(() => {
      expect(screen.getByPlaceholderText('Write a comment…')).toBeInTheDocument()
    })
    return screen.getByPlaceholderText('Write a comment…')
  }
  // Adds one comment through the composer and waits for the pending list.
  async function addComment(text: string) {
    const box = await openCommentBox()
    fireEvent.change(box, { target: { value: text } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /submit all/i })).toBeInTheDocument()
    })
    await waitFor(() => {
      expect(screen.queryByPlaceholderText('Write a comment…')).not.toBeInTheDocument()
    })
  }
  const submitChord = (target: Element = document.body) => fireEvent.keyDown(target, { key: 'Enter', code: 'Enter', ...(IS_MAC ? { metaKey: true } : { ctrlKey: true }) })

  it('submits all comments to chat on the Submit All chord, from outside the panel', async () => {
    vi.useRealTimers()
    render(<Providers><MarkdownPanel {...defaultProps} /></Providers>)
    await addComment('Needs revision')

    await act(async () => { submitChord() })
    expect(defaultProps.onSubmitComments).toHaveBeenCalledTimes(1)
    expect(defaultProps.onSubmitComments).toHaveBeenCalledWith(expect.stringContaining('Needs revision'), 1)
  })

  it('keeps Submit All focused after a failed delivery so Enter retries', async () => {
    vi.useRealTimers()
    const user = userEvent.setup()
    let deliver!: (value: boolean) => void
    const delivery = new Promise<boolean>(resolve => { deliver = resolve })
    const onSubmitComments = vi.fn().mockReturnValueOnce(delivery).mockReturnValue(true)
    render(<Providers><MarkdownPanel {...defaultProps} onSubmitComments={onSubmitComments} /></Providers>)
    await addComment('Needs delivery')
    const button = screen.getByRole('button', { name: /submit all/i })
    button.focus()
    await user.keyboard('{Enter}')
    expect(onSubmitComments).toHaveBeenCalledTimes(1)
    expect(button).toHaveFocus()
    expect(button).not.toBeDisabled()
    expect(button).toHaveAttribute('aria-busy', 'true')
    expect(button).toHaveAttribute('aria-disabled', 'true')
    await user.keyboard('{Enter} ')
    await user.click(button)
    submitChord(button)
    submitChord()
    expect(onSubmitComments).toHaveBeenCalledTimes(1)

    await act(async () => { deliver(false); await delivery })
    await waitFor(() => expect(button).not.toHaveAttribute('aria-busy'))
    expect(screen.getByText('1 comment pending')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /submit all/i })).toBe(button)
    expect(button).toHaveFocus()
    await user.keyboard('{Enter}')
    expect(onSubmitComments).toHaveBeenCalledTimes(2)
    expect(onSubmitComments).toHaveBeenLastCalledWith(expect.stringContaining('Needs delivery'), 1)
    await waitFor(() => expect(screen.queryByRole('button', { name: /submit all/i })).toBeNull())
  })

  it.each([false, true])('preserves a second instruction while delivery is pending (fullscreen=%s)', async fullscreen => {
    vi.useRealTimers()
    let deliver!: (value: boolean) => void
    const delivery = new Promise<boolean>(resolve => { deliver = resolve })
    const onSubmitComments = vi.fn().mockReturnValueOnce(delivery).mockReturnValue(true)
    render(<Providers><MarkdownPanel {...defaultProps} onSubmitComments={onSubmitComments} /></Providers>)
    if (fullscreen) {
      fireEvent.click(screen.getAllByTestId('markdown-panel-more-options')[0])
      fireEvent.click(await screen.findByRole('menuitem', { name: /full screen/i }))
      await screen.findByRole('dialog')
    }
    await addComment('First batch')
    submitChord(fullscreen ? screen.getByRole('dialog') : document.body)
    expect(onSubmitComments).toHaveBeenCalledTimes(1)
    await addComment('Second batch')
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    const box = screen.getByLabelText('Overall instruction')
    fireEvent.change(box, { target: { value: 'Keep the second instruction' } })
    submitChord(box)
    expect(onSubmitComments).toHaveBeenCalledTimes(1)
    expect(screen.getByLabelText('Overall instruction')).toHaveValue('Keep the second instruction')
    expect(screen.getByText('2 comments pending')).toBeInTheDocument()
    expect(screen.getByText('Second batch')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /submit all/i })).toHaveAttribute('aria-disabled', 'true')

    await act(async () => { deliver(true); await delivery })
    await waitFor(() => expect(screen.getByRole('button', { name: /submit all/i })).not.toHaveAttribute('aria-busy'))
    expect(screen.getByText('1 comment pending')).toBeInTheDocument()
    expect(screen.getByText('Second batch')).toBeInTheDocument()
    submitChord(box)
    expect(onSubmitComments).toHaveBeenCalledTimes(2)
    expect(onSubmitComments).toHaveBeenLastCalledWith(expect.stringContaining('Keep the second instruction'), 1)
    expect(onSubmitComments).toHaveBeenLastCalledWith(expect.stringContaining('Second batch'), 1)
    await waitFor(() => expect(screen.queryByRole('button', { name: /submit all/i })).toBeNull())
  })

  it('a sent instruction does not come back in full screen while delivery is pending', async () => {
    vi.useRealTimers()
    let deliver!: (value: boolean) => void
    const delivery = new Promise<boolean>(resolve => { deliver = resolve })
    const onSubmitComments = vi.fn().mockReturnValueOnce(delivery).mockReturnValue(true)
    // A tab identity, so the typed instruction is kept across the inline list's unmount.
    render(<Providers><MarkdownPanel {...defaultProps} scrollMemoryKey="chat-sent-once:tab-1" onSubmitComments={onSubmitComments} /></Providers>)
    await addComment('First batch')
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'Send this once' } })
    submitChord(screen.getByLabelText('Overall instruction'))
    expect(onSubmitComments).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('Send this once'), 1)

    fireEvent.click(screen.getAllByTestId('markdown-panel-more-options')[0])
    fireEvent.click(await screen.findByRole('menuitem', { name: /full screen/i }))
    const dialog = await screen.findByRole('dialog')
    await addComment('Second batch')
    expect(screen.getByText('2 comments pending')).toBeInTheDocument()
    expect(screen.queryByLabelText('Overall instruction')).toBeNull()

    await act(async () => { deliver(true); await delivery })
    await waitFor(() => expect(screen.getByRole('button', { name: /submit all/i })).not.toHaveAttribute('aria-busy'))
    submitChord(dialog)
    expect(onSubmitComments).toHaveBeenCalledTimes(2)
    expect(onSubmitComments.mock.calls[1][0]).toContain('Second batch')
    expect(onSubmitComments.mock.calls[1][0]).not.toContain('Send this once')
  })

  it('an instruction that was not delivered comes back in full screen, opened while the send was pending', async () => {
    vi.useRealTimers()
    let deliver!: (value: boolean) => void
    const delivery = new Promise<boolean>(resolve => { deliver = resolve })
    const onSubmitComments = vi.fn().mockReturnValueOnce(delivery).mockReturnValue(true)
    render(<Providers><MarkdownPanel {...defaultProps} scrollMemoryKey="chat-handed-back:tab-1" onSubmitComments={onSubmitComments} /></Providers>)
    await addComment('First batch')
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'Keep this for retry' } })
    submitChord(screen.getByLabelText('Overall instruction'))
    expect(onSubmitComments).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getAllByTestId('markdown-panel-more-options')[0])
    fireEvent.click(await screen.findByRole('menuitem', { name: /full screen/i }))
    const dialog = await screen.findByRole('dialog')
    expect(screen.queryByLabelText('Overall instruction')).toBeNull()

    await act(async () => { deliver(false); await delivery })
    await waitFor(() => expect(screen.getByLabelText('Overall instruction')).toHaveValue('Keep this for retry'))
    expect(dialog).toContainElement(screen.getByLabelText('Overall instruction'))
    await waitFor(() => expect(screen.getByRole('button', { name: /submit all/i })).not.toHaveAttribute('aria-busy'))
    submitChord(dialog)
    expect(onSubmitComments).toHaveBeenCalledTimes(2)
    expect(onSubmitComments.mock.calls[1][0]).toContain('Keep this for retry')
    expect(onSubmitComments.mock.calls[1][0]).toContain('First batch')
  })

  it('a background tab does not answer the Submit All chord', async () => {
    vi.useRealTimers()
    const view = render(<Providers><MarkdownPanel {...defaultProps} /></Providers>)
    await addComment('Needs revision')
    view.rerender(<Providers><MarkdownPanel {...defaultProps} active={false} /></Providers>)

    submitChord()
    expect(defaultProps.onSubmitComments).not.toHaveBeenCalled()
  })

  it('the Submit All chord in a comment box with nothing typed sends the batch', async () => {
    vi.useRealTimers()
    render(<Providers><MarkdownPanel {...defaultProps} /></Providers>)
    await addComment('Needs revision')
    const box = await openCommentBox('some text')

    await act(async () => { submitChord(box) })
    expect(defaultProps.onSubmitComments).toHaveBeenCalledTimes(1)
    expect(defaultProps.onSubmitComments).toHaveBeenCalledWith(expect.stringContaining('Needs revision'), 1)
    // The empty box closes, as it does on a pointer press of Submit All.
    await waitFor(() => expect(screen.queryByPlaceholderText('Write a comment…')).not.toBeInTheDocument())
  })

  it.each(['false', 'resolved false', 'rejection', 'throw'])('hands the instruction back for a retry after delivery answers %s', async outcome => {
    vi.useRealTimers()
    const onSubmitComments = vi.fn().mockImplementationOnce(() => {
      if (outcome === 'throw') throw new Error('not delivered')
      if (outcome === 'rejection') return Promise.reject(new Error('not delivered'))
      return outcome === 'resolved false' ? Promise.resolve(false) : false
    }).mockReturnValue(true)
    render(<Providers><MarkdownPanel {...defaultProps} onSubmitComments={onSubmitComments} /></Providers>)
    await addComment('Needs delivery')
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'Keep this for retry' } })
    await act(async () => { submitChord(screen.getByLabelText('Overall instruction')) })
    expect(onSubmitComments).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(screen.getByLabelText('Overall instruction')).toHaveValue('Keep this for retry'))
    expect(screen.getByText('1 comment pending')).toBeInTheDocument()
    const button = screen.getByRole('button', { name: /submit all/i })
    await waitFor(() => expect(button).not.toHaveAttribute('aria-busy'))
    expect(button).toHaveFocus()
    submitChord(button)
    expect(onSubmitComments).toHaveBeenCalledTimes(2)
    expect(onSubmitComments).toHaveBeenLastCalledWith(expect.stringContaining('Keep this for retry'), 1)
    await waitFor(() => expect(screen.queryByRole('button', { name: /submit all/i })).toBeNull())
  })

  it('the Submit All chord in a comment box that holds a draft adds it and sends nothing', async () => {
    vi.useRealTimers()
    render(<Providers><MarkdownPanel {...defaultProps} /></Providers>)
    await addComment('Needs revision')
    const box = await openCommentBox('some text')
    fireEvent.change(box, { target: { value: 'not added yet' } })

    submitChord(box)
    await waitFor(() => {
      expect(screen.getByText('2 comments pending')).toBeInTheDocument()
    })
    expect(defaultProps.onSubmitComments).not.toHaveBeenCalled()
  })

  it('a panel hidden behind another Crew does not answer the Submit All chord', async () => {
    vi.useRealTimers()
    const view = render(<Providers><LocalOverlayRoot hidden={false}><MarkdownPanel {...defaultProps} /></LocalOverlayRoot></Providers>)
    await addComment('Needs revision')
    view.rerender(<Providers><LocalOverlayRoot hidden><MarkdownPanel {...defaultProps} /></LocalOverlayRoot></Providers>)

    submitChord()
    expect(defaultProps.onSubmitComments).not.toHaveBeenCalled()
  })

  it('the discard prompt keeps the Submit All chord from the list behind it', async () => {
    vi.useRealTimers()
    render(<Providers><MarkdownPanel {...defaultProps} /></Providers>)
    await addComment('Needs revision')
    const box = await openCommentBox('some text')
    fireEvent.change(box, { target: { value: 'not added yet' } })
    fireEvent.keyDown(box, { key: 'Escape' })
    const prompt = (await screen.findByText('Discard your unsaved comment?')).closest('[role="dialog"]')!

    submitChord(prompt)
    submitChord()
    expect(defaultProps.onSubmitComments).not.toHaveBeenCalled()
  })

  it('the full-screen view answers the Submit All chord', async () => {
    vi.useRealTimers()
    render(<Providers><MarkdownPanel {...defaultProps} /></Providers>)
    await addComment('Needs revision')
    fireEvent.click(screen.getAllByTestId('markdown-panel-more-options')[0])
    fireEvent.click(await screen.findByRole('menuitem', { name: /full screen/i }))
    const dialog = await screen.findByRole('dialog')

    await act(async () => { submitChord(dialog) })
    expect(defaultProps.onSubmitComments).toHaveBeenCalledTimes(1)
  })

  it('dismisses comment hint when Got it is clicked', () => {
    localStorage.removeItem('kirocrew:comment-hint-dismissed')
    render(<Providers><MarkdownPanel {...defaultProps} /></Providers>)
    expect(screen.getByText('Got it')).toBeInTheDocument()
    fireEvent.click(screen.getByText('Got it'))
    expect(screen.queryByText('Got it')).not.toBeInTheDocument()
    expect(localStorage.getItem('kirocrew:comment-hint-dismissed')).toBe('1')
  })

  it('does not show selection toolbar in edit mode', () => {
    render(<Providers><MarkdownPanel {...defaultProps} /></Providers>)
    // 'Edit' is the toolbar's single view-mode toggle button.
    fireEvent.click(screen.getByText('Edit'))
    // Attempt to trigger toolbar — preview container won't exist in edit mode
    fireEvent.mouseUp(document, { clientX: 100, clientY: 80 })
    act(() => { vi.advanceTimersByTime(60) })
    expect(screen.queryByRole('button', { name: 'Comment' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Copy' })).not.toBeInTheDocument()
  })
})
