/**
 * The side panel's close asks before it loses added comments that a full
 * localStorage could not store, navigation opens beside rather than over them,
 * and the tab closes unasked once they are stored.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent } from '@testing-library/react'
import { i18nT } from '../i18n/t'
import { commentsSaveFailed } from '../utils/commentDrafts'
import { createRef, forwardRef, useImperativeHandle } from 'react'
import { act, render, screen, waitFor } from '@testing-library/react'
import type { MarkdownPanelHandle } from '../components/MarkdownPanel'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { PierreEditorHandle } from '../pierre'

vi.mock('../pierre', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  PierreEditor: forwardRef<PierreEditorHandle, { file: { contents: string } }>(
    function PierreEditorStub({ file }, ref) {
      useImperativeHandle(ref, () => ({ jumpToLine: () => {}, focus: () => {} }), [])
      return <div data-testid="pierre-editor" data-value={file.contents} />
    },
  ),
  PierreCode: ({ file }: { file: { contents: string } }) => <div data-testid="pierre-code" data-value={file.contents} />,
  PierreFilePair: () => <div data-testid="pierre-diff" />,
}))

vi.mock('../api/client', () => ({
  api: { artifacts: vi.fn(), artifact: vi.fn(), revealPath: vi.fn(), fileDiff: vi.fn() },
}))

class StubHighlight { constructor(..._ranges: Range[]) {} }
vi.stubGlobal('Highlight', StubHighlight)
vi.stubGlobal('CSS', { highlights: { set: () => {}, delete: () => true } })

const { default: MarkdownPanel } = await import('../components/MarkdownPanel')

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
const wrapper = ({ children }: { children: React.ReactNode }) => (
  <MemoryRouter>
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  </MemoryRouter>
)

const NOTE = '/tmp/notes.md'
const stored = () => JSON.parse(localStorage.getItem('mc-comment-drafts') ?? '{}') as Record<string, { text: string }[]>

let unmountPanel = () => {}
function mount(onClose: () => void, savedBaseline = 'alpha beta gamma\n') {
  const ref = createRef<MarkdownPanelHandle>()
  ;({ unmount: unmountPanel } = render(<MarkdownPanel embedded ref={ref} filePath={NOTE} content={'alpha beta gamma\n'}
    savedBaseline={savedBaseline} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
    onClose={onClose} onSubmitComments={vi.fn()} initialDiffMode={false} />, { wrapper }))
  return ref
}

/** Select `word` in the preview and add `text` as a comment on it. */
async function addComment(word: string, text: string) {
  const node = (await screen.findByText(/alpha beta gamma/)).firstChild as Text
  const start = node.data.indexOf(word)
  const range = document.createRange()
  range.setStart(node, start)
  range.setEnd(node, start + word.length)
  window.getSelection()!.removeAllRanges()
  window.getSelection()!.addRange(range)
  fireEvent.mouseUp(document)
  fireEvent.change(await screen.findByLabelText(i18nT('components.selectionToolbar.comment_input')), { target: { value: text } })
  fireEvent.click(screen.getByLabelText(i18nT('components.commentOverlay.add_comment')))
  await screen.findByText(text)
}

describe('MarkdownPanel close over comments a full localStorage did not store', () => {
  const orig = Storage.prototype.setItem
  beforeEach(() => {
    localStorage.clear()
    Storage.prototype.setItem = function (this: Storage, k: string, v: string) {
      if (k === 'mc-comment-drafts') throw new DOMException('full', 'QuotaExceededError')
      return orig.call(this, k, v)
    }
  })
  afterEach(() => { Storage.prototype.setItem = orig })

  it('asks before closing, and Cancel keeps the comment', async () => {
    const onClose = vi.fn()
    const ref = mount(onClose)
    await addComment('beta', 'only in memory')
    expect(stored()[NOTE]).toBeUndefined()
    act(() => ref.current!.requestClose())
    expect(await screen.findByText(i18nT('components.markdownPanel.discard_unsaved_comment'))).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.confirmDialog.cancel') }))
    await waitFor(() => expect(screen.queryByText(i18nT('components.markdownPanel.discard_unsaved_comment'))).not.toBeInTheDocument())
    expect(onClose).not.toHaveBeenCalled()
    expect(screen.getByText('only in memory')).toBeInTheDocument()
  })

  it('navigation does not re-target the tab over them', async () => {
    const ref = mount(vi.fn())
    await addComment('beta', 'only in memory')
    let stillClean: (() => boolean) | undefined
    act(() => ref.current!.requestNavigate(check => { stillClean = check }))
    await waitFor(() => expect(stillClean).toBeDefined())
    expect(stillClean!()).toBe(false)
  })

  it('a confirmed discard of unsaved edits drops the record with the panel', async () => {
    const onClose = vi.fn()
    const ref = mount(onClose, 'older text\n')
    await addComment('beta', 'only in memory')
    act(() => ref.current!.requestClose())
    fireEvent.click(await screen.findByRole('button', { name: i18nT('components.markdownPanel.discard_changes_button') }))
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce())
    expect(commentsSaveFailed(NOTE)).toBe(false)
  })

  it('drops the record when the panel unmounts without a close', async () => {
    mount(vi.fn())
    await addComment('beta', 'only in memory')
    expect(commentsSaveFailed(NOTE)).toBe(true)
    unmountPanel()
    expect(commentsSaveFailed(NOTE)).toBe(false)
  })

  it('tells a batch-closing host about them, and discards them when told to', async () => {
    const ref = mount(vi.fn())
    expect(ref.current!.hasUnsavedComments()).toBe(false)
    await addComment('beta', 'only in memory')
    expect(ref.current!.hasUnsavedComments()).toBe(true)
    act(() => ref.current!.discardComments())
    expect(commentsSaveFailed(NOTE)).toBe(false)
    expect(ref.current!.hasUnsavedComments()).toBe(false)
  })

  it('reports an open comment draft, and a discarded one does not come back on reopen', async () => {
    const openComposer = async () => {
      const node = (await screen.findByText(/alpha beta gamma/)).firstChild as Text
      const range = document.createRange()
      range.setStart(node, node.data.indexOf('beta'))
      range.setEnd(node, node.data.indexOf('beta') + 4)
      window.getSelection()!.removeAllRanges()
      window.getSelection()!.addRange(range)
      fireEvent.mouseUp(document)
      return await screen.findByLabelText(i18nT('components.selectionToolbar.comment_input')) as HTMLTextAreaElement
    }
    const ref = mount(vi.fn())
    fireEvent.change(await openComposer(), { target: { value: 'half typed' } })
    await waitFor(() => expect(ref.current!.hasUnsavedComments()).toBe(true))
    act(() => ref.current!.discardComments())
    unmountPanel()
    mount(vi.fn())
    expect((await openComposer()).value).toBe('')
  })

  it('closes without asking once a later save stores the comments', async () => {
    const onClose = vi.fn()
    const ref = mount(onClose)
    await addComment('beta', 'only in memory')
    Storage.prototype.setItem = orig
    await addComment('gamma', 'saved now')
    expect(stored()[NOTE].map(c => c.text)).toEqual(['only in memory', 'saved now'])
    act(() => ref.current!.requestClose())
    expect(onClose).toHaveBeenCalledOnce()
  })
})
