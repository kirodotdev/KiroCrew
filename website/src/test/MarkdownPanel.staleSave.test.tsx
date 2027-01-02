// A save refused as file_changed keeps the buffer and offers Overwrite.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, act, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { createTestStore } from './helpers'
import MarkdownPanel from '../components/MarkdownPanel'
import { FileChangedOnDiskError } from '../hooks/usePanelDocumentActions'

vi.mock('../pierre', () => ({ PierreCode: () => null, PierreEditor: () => null, PierreFilePair: () => null }))
vi.mock('../components/CodeEditor', () => ({
  CodeEditor: ({ content }: { content: string }) => <textarea aria-label="Code" data-testid="code-editor" value={content} readOnly />,
}))

const PATH = '/home/user/app/main.py'
type OnSave = (p: string, c: string, e?: string) => Promise<void>

async function renderDirty(onSave: OnSave, onClose: (c: boolean) => void | boolean | Promise<void | boolean> = vi.fn()) {
  const store = createTestStore()
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const ui = (content: string) => (
    <Provider store={store}>
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <MarkdownPanel embedded filePath={PATH} content={content} savedBaseline="opened" onContentChange={vi.fn()} onSave={onSave} onClose={onClose} />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>
  )
  const { rerender } = render(ui('mine'))
  await act(async () => {})
  return (content: string) => rerender(ui(content))
}

describe('MarkdownPanel: a save refused as file_changed', () => {
  beforeEach(() => {
    globalThis.fetch = vi.fn(() => Promise.resolve({
      ok: true, status: 200, headers: { get: () => null }, text: () => Promise.resolve('opened'), json: () => Promise.resolve({}),
    } as unknown as Response)) as unknown as typeof fetch
  })

  it('keeps the edits, shows the notice, and Overwrite saves with no baseline', async () => {
    const onSave = vi.fn<OnSave>().mockRejectedValueOnce(new FileChangedOnDiskError()).mockResolvedValueOnce(undefined)
    await renderDirty(onSave)
    await act(async () => { fireEvent.click(screen.getAllByRole('button', { name: 'Save' })[0]) })
    expect(onSave).toHaveBeenLastCalledWith(PATH, 'mine', 'opened')
    expect(screen.getByTestId('markdown-panel-stale-save')).toBeInTheDocument()
    expect(screen.queryByTestId('markdown-panel-save-error')).toBeNull()

    await act(async () => { fireEvent.click(screen.getByTestId('markdown-panel-stale-overwrite')) })
    expect(onSave).toHaveBeenLastCalledWith(PATH, 'mine')
    expect(screen.queryByTestId('markdown-panel-stale-save')).toBeNull()
  })

  it('runs one save at a time, and the next save expects what the last one wrote', async () => {
    let finish!: () => void
    const onSave = vi.fn<OnSave>(() => new Promise<void>(r => { finish = r }))
    const setContent = await renderDirty(onSave)
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    expect(onSave).toHaveBeenCalledTimes(1)
    await act(async () => { finish() })
    // The host has not moved `savedBaseline` yet; the panel's own baseline has.
    await act(async () => { setContent('mine2') })
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    expect(onSave).toHaveBeenLastCalledWith(PATH, 'mine2', 'mine')
    await act(async () => { finish() })
  })

  it('saves newer text only after the save in flight succeeds', async () => {
    const finishers: (() => void)[] = []
    const onSave = vi.fn<OnSave>(() => new Promise<void>(r => { finishers.push(r) }))
    const setContent = await renderDirty(onSave)
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    await act(async () => { setContent('mine2') })
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    expect(onSave).toHaveBeenCalledTimes(1)
    await act(async () => { finishers[0]() })
    expect(onSave).toHaveBeenCalledTimes(2)
    expect(onSave).toHaveBeenLastCalledWith(PATH, 'mine2', 'mine')
    await act(async () => { finishers[1]() })
  })

  it('saves the text asked for last, even when it matches the write in flight', async () => {
    const finishers: (() => void)[] = []
    const onSave = vi.fn<OnSave>(() => new Promise<void>(r => { finishers.push(r) }))
    const setContent = await renderDirty(onSave)
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    await act(async () => { setContent('mine2') })
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    // Undo back to the text being written, and save again.
    await act(async () => { setContent('mine') })
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    await act(async () => { finishers[0]() })
    await act(async () => { finishers[1]() })
    await act(async () => { finishers[2]() })
    expect(onSave.mock.calls.map(c => c[1])).toEqual(['mine', 'mine2', 'mine'])
  })

  it('drops a queued save once its edits are discarded', async () => {
    const finishers: (() => void)[] = []
    const onSave = vi.fn<OnSave>(() => new Promise<void>(r => { finishers.push(r) }))
    const setContent = await renderDirty(onSave)
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    await act(async () => { setContent('mine2') })
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    fireEvent.click(screen.getAllByText('Cancel')[0])
    const dialog = await screen.findByRole('dialog')
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Discard changes' })) })
    await act(async () => { finishers[0]() })
    expect(onSave).toHaveBeenCalledTimes(1)
  })

  it('drops a queued save once a close discards the edits, while the host still waits', async () => {
    const finishers: (() => void)[] = []
    const onSave = vi.fn<OnSave>(() => new Promise<void>(r => { finishers.push(r) }))
    // The host (the file pop-out) holds its own prompt open.
    const onClose = vi.fn(() => new Promise<boolean>(() => {}))
    const setContent = await renderDirty(onSave, onClose)
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    await act(async () => { setContent('mine2') })
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    fireEvent.keyDown(document, { key: 'Escape' })
    const dialog = await screen.findByRole('dialog')
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Discard changes' })) })
    expect(onClose).toHaveBeenCalledOnce()
    await act(async () => { finishers[0]() })
    expect(onSave).toHaveBeenCalledTimes(1)
  })

  it('keeps the queued save dropped when the host declines the close, and a new save writes the edits', async () => {
    const finishers: (() => void)[] = []
    const onSave = vi.fn<OnSave>(() => new Promise<void>(r => { finishers.push(r) }))
    let decline!: (v: boolean) => void
    const onClose = vi.fn(() => new Promise<boolean>(r => { decline = r }))
    const setContent = await renderDirty(onSave, onClose)
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    await act(async () => { setContent('mine2') })
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    fireEvent.keyDown(document, { key: 'Escape' })
    const dialog = await screen.findByRole('dialog')
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Discard changes' })) })
    // The host keeps the panel open.
    await act(async () => { decline(false) })
    await act(async () => { finishers[0]() })
    // The save queued before the discard stayed dropped.
    expect(onSave).toHaveBeenCalledTimes(1)
    await act(async () => { setContent('mine3') })
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    expect(onSave.mock.calls.map(c => c[1])).toEqual(['mine', 'mine3'])
    await act(async () => { finishers[1]() })
  })

  it('still runs a save asked for after the discard, once the write in flight lands', async () => {
    const finishers: (() => void)[] = []
    const onSave = vi.fn<OnSave>(() => new Promise<void>(r => { finishers.push(r) }))
    const setContent = await renderDirty(onSave)
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    await act(async () => { setContent('mine2') })
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    fireEvent.click(screen.getAllByText('Cancel')[0])
    const dialog = await screen.findByRole('dialog')
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Discard changes' })) })
    await act(async () => { setContent('mine3') })
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    expect(onSave).toHaveBeenCalledTimes(1)
    await act(async () => { finishers[0]() })
    expect(onSave.mock.calls.map(c => c[1])).toEqual(['mine', 'mine3'])
    await act(async () => { finishers[1]() })
  })
})
