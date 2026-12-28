/**
 * The side panel's close asks before it loses added comments that a full
 * localStorage could not store, navigation opens beside rather than over them,
 * and the tab closes unasked once they are stored. It also asks about a typed
 * draft a chat switch stored with no comment box open.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent } from '@testing-library/react'
import { i18nT } from '../i18n/t'
import { commentsSaveFailed } from '../utils/commentDrafts'
import { composerDraftStoreFor } from '../utils/composerDraftStore'
import { createRef, forwardRef, useImperativeHandle } from 'react'
import { act, render, screen, waitFor, within } from '@testing-library/react'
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
    fireEvent.click(await screen.findByRole('button', { name: i18nT('components.markdownPanel.discard_comment_button') }))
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

/** Select `beta` in the preview and hand back the comment box that opens. */
async function openComposer() {
  const node = (await screen.findByText(/alpha beta gamma/)).firstChild as Text
  const range = document.createRange()
  range.setStart(node, node.data.indexOf('beta'))
  range.setEnd(node, node.data.indexOf('beta') + 4)
  window.getSelection()!.removeAllRanges()
  window.getSelection()!.addRange(range)
  fireEvent.mouseUp(document)
  return await screen.findByLabelText(i18nT('components.selectionToolbar.comment_input')) as HTMLTextAreaElement
}

describe('MarkdownPanel close over a draft a chat switch stored', () => {
  beforeEach(() => { localStorage.clear(); sessionStorage.clear() })

  it('asks before closing, and a confirmed discard keeps the draft from coming back', async () => {
    mount(vi.fn())
    fireEvent.change(await openComposer(), { target: { value: 'half typed' } })
    // The chat switch: the panel unmounts with the box open, and comes back
    // with no box until the passage is selected again.
    unmountPanel()
    const onClose = vi.fn()
    const ref = mount(onClose)
    await screen.findByText(/alpha beta gamma/)
    expect(ref.current!.hasUnsavedComments()).toBe(true)
    act(() => ref.current!.requestClose())
    fireEvent.click(await screen.findByRole('button', { name: i18nT('components.markdownPanel.discard_comment_button') }))
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce())
    unmountPanel()
    mount(vi.fn())
    expect((await openComposer()).value).toBe('')
  })

  it('asks separately about a comment after unsaved edits, and Cancel keeps both open', async () => {
    const onClose = vi.fn()
    const ref = mount(onClose, 'older text\n')
    fireEvent.change(await openComposer(), { target: { value: 'half typed' } })

    act(() => ref.current!.requestClose())
    fireEvent.click(await screen.findByRole('button', { name: i18nT('components.markdownPanel.discard_changes_button') }))
    const prompt = (await screen.findByText(i18nT('components.markdownPanel.discard_unsaved_comment'))).closest('[role="dialog"]') as HTMLElement
    fireEvent.click(within(prompt).getByRole('button', { name: i18nT('components.confirmDialog.cancel') }))

    await waitFor(() => expect(screen.queryByText(i18nT('components.markdownPanel.discard_unsaved_comment'))).not.toBeInTheDocument())
    expect(onClose).not.toHaveBeenCalled()
    expect(await openComposer()).toHaveValue('half typed')
  })

  it('a confirmed discard of unsaved edits drops it too', async () => {
    mount(vi.fn(), 'older text\n')
    fireEvent.change(await openComposer(), { target: { value: 'half typed' } })
    unmountPanel()
    const onClose = vi.fn()
    const ref = mount(onClose, 'older text\n')
    await screen.findByText(/alpha beta gamma/)
    act(() => ref.current!.requestClose())
    fireEvent.click(await screen.findByRole('button', { name: i18nT('components.markdownPanel.discard_changes_button') }))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('components.markdownPanel.discard_comment_button') }))
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce())
    unmountPanel()
    mount(vi.fn())
    expect((await openComposer()).value).toBe('')
  })

  it('a batch discard clears only drafts that were unheld when the host checked', async () => {
    const store = composerDraftStoreFor(`mc-comment-composer-draft:${NOTE}`)
    store.write('posting A', 'alpha', 0)
    store.hold('alpha', 0, 'posting A')
    store.write('typed B', 'beta', 6)
    const ref = mount(vi.fn())
    await screen.findByText(/alpha beta gamma/)

    expect(ref.current!.hasUnsavedComments()).toBe(true)
    store.release('alpha', 0, 'posting A')
    act(() => ref.current!.discardComments())

    expect(store.read('alpha', 0)).toBe('posting A')
    expect(store.read('beta', 6)).toBeNull()
  })

  it('a batch close\'s discard drops it too', async () => {
    mount(vi.fn())
    fireEvent.change(await openComposer(), { target: { value: 'half typed' } })
    unmountPanel()
    const ref = mount(vi.fn())
    await screen.findByText(/alpha beta gamma/)
    expect(ref.current!.hasUnsavedComments()).toBe(true)
    act(() => ref.current!.discardComments())
    expect(ref.current!.hasUnsavedComments()).toBe(false)
    unmountPanel()
    mount(vi.fn())
    expect((await openComposer()).value).toBe('')
  })
})
