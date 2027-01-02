/**
 * A side-panel file pops out into its own window (#25804): the file preview's
 * ⋯ menu opens `/popout/file` for that file and the chat it was opened for,
 * and that window is the same file viewer, reading and saving the file for
 * that chat.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { render, screen, fireEvent, act, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { createConnectedTestStore, createTestStore } from './helpers'
import { pressMouse } from './mousePress'
import { i18nT } from '../i18n/t'

vi.mock('../pierre', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  PierreCode: () => <div data-testid="pierre-code" />,
  PierreEditor: () => <div data-testid="pierre-editor" />,
  PierreFilePair: () => <div data-testid="pierre-diff" />,
}))
vi.mock('../components/CodeEditor', () => ({
  CodeEditor: ({ content, onChange }: { content: string; onChange: (v: string) => void }) => (
    <textarea aria-label="source" data-testid="code-editor" value={content} onChange={e => onChange(e.target.value)} />
  ),
}))
vi.mock('../api/client', () => ({
  api: {
    // `/w/linked.py` is already in the artifact library, so its header offers Open as artifact.
    artifacts: vi.fn(async ({ source_path }: { source_path: string }) => ({
      artifacts: source_path === '/w/linked.py' ? [{ slug: 'linked', name: 'Linked' }] : [],
    })),
    artifact: vi.fn().mockResolvedValue({ live_dirty: false, pinned: false }),
    createArtifact: vi.fn().mockResolvedValue({ slug: 'main', version: 1 }),
    fileDiff: vi.fn().mockResolvedValue({ diff: '', original: '', status: 'clean' }),
    revealPath: vi.fn(),
    sendChat: vi.fn(),
  },
}))
vi.mock('../utils/filePopout', async importOriginal => ({
  ...(await importOriginal<typeof import('../utils/filePopout')>()),
  forwardToMain: vi.fn(),
  closeSelf: vi.fn(),
}))

const { default: MarkdownPanel } = await import('../components/MarkdownPanel')
const { default: FilePopoutFrame } = await import('../pages/FilePopoutFrame')
const { openFilePopout, forwardToMain, closeSelf } = await import('../utils/filePopout')
const { __resetComposerDraftsForTests } = await import('../utils/composerDraftStore')
const { IMAGE_BOX_DRAFT_SLOT, imageBoxDraftStoreKey, serializeImageBoxDraft } = await import('../utils/imageComments')
const { api } = await import('../api/client')
const { purgeDocumentBodiesForRedactionChange } = await import('../hooks/usePanelTabs')
const { commentsRefusedCopy, commentsSentCopy, deliveryUnconfirmedCommentsCopy } = await import('../chat-core/transport/receiptCopy')

/** What the gateway answers for the file: its text, or 404 once it is deleted. */
let disk: { text: string; status: number } = { text: 'print(1)\n', status: 200 }

const fetchMock = vi.fn(async (input: unknown, _init?: RequestInit) => {
  const url = String(input)
  if (url.startsWith('/api/knowledge/config')) return { ok: true, json: async () => ({ enabled: false, supported_formats: [] }) }
  if (url.startsWith('/api/knowledge/sources')) return { ok: true, json: async () => [] }
  if (url.startsWith('/api/file-read')) {
    const { text, status } = disk
    return { ok: status === 200, status, headers: { get: () => null }, text: async () => text, json: async () => ({}) }
  }
  return { ok: true, status: 200, headers: { get: () => null }, text: async () => 'print(1)\n', json: async () => ({}) }
})

function renderIn(node: ReactNode, entry = '/', basename?: string, qc = new QueryClient({ defaultOptions: { queries: { retry: false } } }), store = createTestStore()) {
  return render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={[entry]} basename={basename}>{node}</MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

const popOutRow = () => screen.getByRole('menuitem', { name: i18nT('components.markdownPanel.pop_out_to_window') })

/** Whether closing the window now would ask first. */
function closeAsks(): boolean {
  const e = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(e)
  return e.defaultPrevented
}

beforeEach(() => {
  localStorage.clear()
  disk = { text: 'print(1)\n', status: 200 }
  fetchMock.mockClear()
  vi.mocked(forwardToMain).mockClear()
  vi.mocked(api.sendChat).mockReset()
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('popping a side-panel file out to its own window', () => {
  it('opens the file in its own window, for the chat it was opened for', () => {
    const open = vi.spyOn(window, 'open').mockReturnValue({ focus: vi.fn(), closed: false } as unknown as Window)
    renderIn(
      <MarkdownPanel embedded filePath="/w/main.py" content={'print(1)\n'} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
        onClose={vi.fn()} onPopout={() => openFilePopout('/w/main.py', 'chat-1')} />,
    )
    fireEvent.click(screen.getAllByTestId('markdown-panel-more-options')[0])
    fireEvent.click(popOutRow())
    expect(open).toHaveBeenCalledTimes(1)
    expect(open.mock.calls[0][0]).toBe(`${window.location.origin}/popout/file?path=%2Fw%2Fmain.py&sid=chat-1`)
  })

  it('gives two files whose paths differ only in punctuation a window each', () => {
    const open = vi.spyOn(window, 'open').mockImplementation(() => ({ focus: vi.fn(), closed: false }) as unknown as Window)
    openFilePopout('/w/a b.md', null)
    openFilePopout('/w/a_b.md', null)
    expect(open).toHaveBeenCalledTimes(2)
    expect(open.mock.calls[0][1]).not.toBe(open.mock.calls[1][1])
  })

  it('waits for unsaved edits, since the new window reads the file from disk', () => {
    const onPopout = vi.fn()
    renderIn(
      <MarkdownPanel embedded filePath="/w/main.py" content={'print(2)\n'} savedBaseline={'print(1)\n'} onContentChange={vi.fn()}
        onSave={vi.fn(async () => {})} onClose={vi.fn()} onPopout={onPopout} />,
    )
    fireEvent.click(screen.getAllByTestId('markdown-panel-more-options')[0])
    expect(popOutRow()).toBeDisabled()
    fireEvent.click(popOutRow())
    expect(onPopout).not.toHaveBeenCalled()
  })

  it('the window reads the file for its chat, asks before closing over edits, and saves through that chat', async () => {
    renderIn(<FilePopoutFrame />, '/popout/file?path=%2Fw%2Fmain.py&sid=chat-1')
    const editor = await screen.findByTestId('code-editor')
    expect(editor).toHaveValue('print(1)\n')
    expect(fetchMock).toHaveBeenCalledWith('/api/file-read?path=%2Fw%2Fmain.py&slot=chat-1', expect.anything())
    expect(closeAsks()).toBe(false)

    fireEvent.change(editor, { target: { value: 'print(2)\n' } })
    expect(closeAsks()).toBe(true)

    await act(async () => { fireEvent.click(screen.getAllByRole('button', { name: 'Save' })[0]) })
    expect(fetchMock).toHaveBeenCalledWith('/api/file-write?slot=chat-1', expect.objectContaining({
      method: 'POST', body: JSON.stringify({ path: '/w/main.py', content: 'print(2)\n', expected: 'print(1)\n' }),
    }))
    await waitFor(() => expect(closeAsks()).toBe(false))
  })

  it('titles the window with the file name, so pop-outs can be told apart', async () => {
    renderIn(<FilePopoutFrame />, '/popout/file?path=%2Fw%2Fsrc%2Fmain.py&sid=chat-1')
    expect(document.title).toBe('main.py — Kiro Crew')
    await screen.findByTestId('code-editor') // the file it is reading arrives
    expect(document.title).toBe('main.py — Kiro Crew')
  })

  it("hands the panel's own exits to the main dashboard and keeps the window's unsaved edits", async () => {
    // Served under a sub-path: the main dashboard is handed the path without it.
    renderIn(<FilePopoutFrame />, '/crew/popout/file?path=%2Fw%2Flinked.py&sid=chat-1', '/crew')
    const editor = await screen.findByTestId('code-editor')
    fireEvent.change(editor, { target: { value: 'print(2)\n' } })
    const openArtifact = await screen.findAllByRole('button', { name: i18nT('components.markdownPanel.open_as_artifact') })
    fireEvent.click(openArtifact[0])
    expect(forwardToMain).toHaveBeenCalledWith({ path: '/artifacts/linked', search: undefined })
    expect(screen.getByTestId('code-editor')).toHaveValue('print(2)\n')
    expect(closeAsks()).toBe(true)
  })

  it("adds the file to the artifact library for the window's chat, which is not its active chat", async () => {
    // The window's own address: the chat is read from it, as in a real pop-out.
    const before = window.location.pathname + window.location.search
    window.history.replaceState(null, '', '/popout/file?path=%2Fw%2Fmain.py&sid=chat-1')
    onTestFinished(() => window.history.replaceState(null, '', before))
    renderIn(<FilePopoutFrame />, '/popout/file?path=%2Fw%2Fmain.py&sid=chat-1')
    const add = await screen.findAllByRole('button', { name: i18nT('components.markdownPanel.add_to_artifact_library') })
    await act(async () => { fireEvent.click(add[0]) })
    await waitFor(() => expect(api.createArtifact).toHaveBeenCalledWith(
      expect.objectContaining({ source_path: '/w/main.py', origin_session_key: 'chat-1' }), 'dashboard:chat-1'))
  })

  it('turning redaction back on drops a clean copy and reads the file again, and keeps unsaved edits', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    disk = { text: 'TOKEN=raw\n', status: 200 }
    renderIn(<FilePopoutFrame />, '/popout/file?path=%2Fw%2Fmain.py&sid=chat-1', undefined, qc)
    expect(await screen.findByTestId('code-editor')).toHaveValue('TOKEN=raw\n')

    disk = { text: 'TOKEN=[REDACTED]\n', status: 200 }
    act(() => { purgeDocumentBodiesForRedactionChange(qc) })
    await waitFor(() => expect(screen.getByTestId('code-editor')).toHaveValue('TOKEN=[REDACTED]\n'))

    fireEvent.change(screen.getByTestId('code-editor'), { target: { value: 'TOKEN=mine\n' } })
    act(() => { purgeDocumentBodiesForRedactionChange(qc) })
    expect(screen.getByTestId('code-editor')).toHaveValue('TOKEN=mine\n')
  })

  describe('inline comments (#57018)', () => {
    const NOTE = '/w/notes.md'
    /** The pop-out's own entry in the pending-comment store, per chat. */
    const popoutEntry = (sid: string) => `popout:${sid}:${NOTE}`
    const query = (sid: string) => `path=%2Fw%2Fnotes.md&sid=${sid}`
    const submitAll = () => screen.findAllByRole('button', { name: new RegExp(i18nT('components.commentOverlay.submit_all')) })
    const stored = () => JSON.parse(localStorage.getItem('mc-comment-drafts') ?? '{}') as Record<string, { id: string; text: string }[]>
    const storedTexts = (entry: string) => (stored()[entry] ?? []).map(c => c.text)
    const seed = (drafts: Record<string, { id: string; anchor: string; text: string }[]>) =>
      localStorage.setItem('mc-comment-drafts', JSON.stringify(drafts))
    beforeEach(() => {
      disk = { text: 'alpha beta gamma\n', status: 200 }
      seed({ [popoutEntry('chat-1')]: [{ id: 'c1', anchor: 'beta', text: 'needs a citation' }] })
      vi.mocked(closeSelf).mockClear()
    })
    afterEach(() => { sessionStorage.clear() })
    const mount = (q: string, store = createConnectedTestStore()) => renderIn(<FilePopoutFrame />, `/popout/file?${q}`, undefined, undefined, store)
    const withChat = (title: string) => createConnectedTestStore({ dashboard: { slots: [{ key: 'chat-1', title }] } } as never)
    const instruction = () => screen.queryByLabelText(i18nT('components.commentOverlay.additional_prompt'))
    const toggleInstruction = () => fireEvent.click(screen.getByRole('button', { name: i18nT('components.commentOverlay.toggle_additional_prompt') }))
    const typeInstruction = (text: string) => {
      toggleInstruction()
      fireEvent.change(instruction()!, { target: { value: text } })
    }
    /** Select `word` in the rendered preview and add `text` as a comment on it. */
    const addComment = async (word: string, text: string) => {
      const node = (await screen.findByText(/alpha beta gamma/)).firstChild as Text
      const start = node.data.indexOf(word)
      const range = document.createRange()
      range.setStart(node, start)
      range.setEnd(node, start + word.length)
      const sel = window.getSelection()!
      sel.removeAllRanges()
      sel.addRange(range)
      fireEvent.mouseUp(document)
      fireEvent.change(await screen.findByLabelText(i18nT('components.selectionToolbar.comment_input')), { target: { value: text } })
      fireEvent.click(screen.getByLabelText(i18nT('components.commentOverlay.add_comment')))
      await screen.findByText(text)
    }

    it('sends the comments to the chat the window was opened for, and clears them once delivered', async () => {
      vi.mocked(api.sendChat).mockResolvedValue({ ok: true, json: async () => ({ ok: true }) } as never)
      mount(query('chat-1'))
      expect(await screen.findByText('needs a citation')).toBeInTheDocument()
      await act(async () => { fireEvent.click((await submitAll())[0]) })
      await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
      const [message, slot] = vi.mocked(api.sendChat).mock.calls[0]
      expect(slot).toBe('chat-1')
      expect(message).toContain('needs a citation')
      await waitFor(() => expect(screen.queryByText('needs a citation')).not.toBeInTheDocument())
      expect(stored()[popoutEntry('chat-1')]).toBeUndefined()
    })

    it('clears the overall instruction sent with the comments once they are delivered', async () => {
      vi.mocked(api.sendChat).mockResolvedValue({ ok: true, json: async () => ({ ok: true }) } as never)
      mount(query('chat-1'))
      expect(await screen.findByText('needs a citation')).toBeInTheDocument()
      typeInstruction('be brief')
      await act(async () => { fireEvent.click((await submitAll())[0]) })
      expect(vi.mocked(api.sendChat).mock.calls[0][0]).toContain('be brief')
      await waitFor(() => expect(screen.queryByText('needs a citation')).not.toBeInTheDocument())
      expect(instruction()).toBeNull()
    })

    it('keeps the comments when the chat refuses them, and says the chat did not receive them, naming it', async () => {
      vi.mocked(api.sendChat).mockResolvedValue({ ok: false, status: 409, json: async () => ({ error: 'The chat is closed.' }) } as never)
      mount(query('chat-1'), withChat('Release notes'))
      expect(await screen.findByText('needs a citation')).toBeInTheDocument()
      await act(async () => { fireEvent.click((await submitAll())[0]) })
      expect(await screen.findByText(commentsRefusedCopy('Release notes'))).toBeInTheDocument()
      // The server's own reason is logged, not shown, as on the crewmate page.
      expect(screen.queryByText('The chat is closed.')).not.toBeInTheDocument()
      expect(screen.queryByText(deliveryUnconfirmedCommentsCopy())).not.toBeInTheDocument()
      // "Ask the agent" would load /chat in this window over its unsaved edits.
      expect(screen.queryByRole('button', { name: i18nT('components.askAgent.ask_the_agent') })).not.toBeInTheDocument()
      expect(screen.getByText('needs a citation')).toBeInTheDocument()
      expect(storedTexts(popoutEntry('chat-1'))).toEqual(['needs a citation'])
    })

    it('keeps the overall instruction when the chat refuses the comments', async () => {
      seed({ [popoutEntry('chat-2')]: [{ id: 'c1', anchor: 'beta', text: 'needs a citation' }] })
      vi.mocked(api.sendChat).mockResolvedValue({ ok: false, status: 409, json: async () => ({}) } as never)
      mount(query('chat-2'))
      expect(await screen.findByText('needs a citation')).toBeInTheDocument()
      typeInstruction('be brief')
      await act(async () => { fireEvent.click((await submitAll())[0]) })
      expect(await screen.findByText(commentsRefusedCopy(i18nT('pages.chat.sessionMessageCard.this_session')))).toBeInTheDocument()
      expect(instruction()).toHaveValue('be brief')
    })

    it('a refusal for a chat with no title here names it generically', async () => {
      vi.mocked(api.sendChat).mockResolvedValue({ ok: false, status: 409, json: async () => ({}) } as never)
      mount(query('chat-1'))
      expect(await screen.findByText('needs a citation')).toBeInTheDocument()
      await act(async () => { fireEvent.click((await submitAll())[0]) })
      expect(await screen.findByText(commentsRefusedCopy(i18nT('pages.chat.sessionMessageCard.this_session')))).toBeInTheDocument()
    })

    it('a send whose delivery is not confirmed keeps the unconfirmed copy', async () => {
      vi.mocked(api.sendChat).mockRejectedValue(new TypeError('Failed to fetch'))
      mount(query('chat-1'))
      expect(await screen.findByText('needs a citation')).toBeInTheDocument()
      await act(async () => { fireEvent.click((await submitAll())[0]) })
      expect(await screen.findByText(deliveryUnconfirmedCommentsCopy())).toBeInTheDocument()
      expect(screen.getByText('needs a citation')).toBeInTheDocument()
    })

    it("keeps its comments apart from the side panel's for the same file, each way", async () => {
      seed({
        [NOTE]: [{ id: 's1', anchor: 'alpha', text: 'from the side panel' }],
        [popoutEntry('chat-1')]: [{ id: 'c1', anchor: 'beta', text: 'needs a citation' }],
      })
      const { unmount } = mount(query('chat-1'))
      expect(await screen.findByText('needs a citation')).toBeInTheDocument()
      expect(screen.queryByText('from the side panel')).not.toBeInTheDocument()
      await addComment('gamma', 'from the pop-out')
      await waitFor(() => expect(storedTexts(popoutEntry('chat-1'))).toEqual(['needs a citation', 'from the pop-out']))
      expect(storedTexts(NOTE)).toEqual(['from the side panel'])
      unmount()

      // The side panel's tab for the file: its own list, and its changes stay in it.
      renderIn(
        <MarkdownPanel embedded filePath={NOTE} content={'alpha beta gamma\n'} onContentChange={vi.fn()} onSave={vi.fn(async () => {})}
          onClose={vi.fn()} onSubmitComments={vi.fn()} />,
      )
      expect(await screen.findByText('from the side panel')).toBeInTheDocument()
      expect(screen.queryByText('from the pop-out')).not.toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: i18nT('components.commentOverlay.remove') }))
      await waitFor(() => expect(stored()[NOTE]).toBeUndefined())
      expect(storedTexts(popoutEntry('chat-1'))).toEqual(['needs a citation', 'from the pop-out'])
    })

    it('reopened on the same chat and file, the window has its pending comments back; another chat does not', async () => {
      const first = mount(query('chat-1'))
      await addComment('gamma', 'from the pop-out')
      first.unmount()

      const again = mount(query('chat-1'))
      expect(await screen.findByText('from the pop-out')).toBeInTheDocument()
      expect(screen.getByText('needs a citation')).toBeInTheDocument()
      again.unmount()

      mount(query('chat-3'))
      expect(await screen.findByText(/alpha beta gamma/)).toBeInTheDocument()
      expect(screen.queryByText('from the pop-out')).not.toBeInTheDocument()
    })

    it('keeps the overall instruction across the full-screen view', async () => {
      seed({ [popoutEntry('chat-4')]: [{ id: 'c1', anchor: 'beta', text: 'needs a citation' }] })
      mount(query('chat-4'))
      expect(await screen.findByText('needs a citation')).toBeInTheDocument()
      typeInstruction('be brief')
      fireEvent.click(screen.getAllByTestId('markdown-panel-more-options')[0])
      fireEvent.click(screen.getByText(i18nT('components.markdownPanel.full_screen')))
      await screen.findByRole('dialog')
      expect(instruction()).toHaveValue('be brief')
    })

    it('in full screen, shows a refused send inside the full-screen view, and a delivered one leaves its list', async () => {
      seed({ [popoutEntry('chat-7')]: [{ id: 'c1', anchor: 'beta', text: 'needs a citation' }] })
      vi.mocked(api.sendChat).mockResolvedValueOnce({ ok: false, status: 409, json: async () => ({}) } as never)
      mount(query('chat-7'))
      expect(await screen.findByText('needs a citation')).toBeInTheDocument()
      fireEvent.click(screen.getAllByTestId('markdown-panel-more-options')[0])
      fireEvent.click(screen.getByText(i18nT('components.markdownPanel.full_screen')))
      const dialog = await screen.findByRole('dialog')
      const sendAll = () => within(dialog).getByRole('button', { name: new RegExp(i18nT('components.commentOverlay.submit_all')) })

      await act(async () => { fireEvent.click(sendAll()) })
      expect(await within(dialog).findByText(commentsRefusedCopy(i18nT('pages.chat.sessionMessageCard.this_session')))).toBeInTheDocument()

      vi.mocked(api.sendChat).mockResolvedValueOnce({ ok: true, json: async () => ({ ok: true }) } as never)
      await act(async () => { fireEvent.click(sendAll()) })
      await waitFor(() => expect(within(dialog).queryByText('needs a citation')).not.toBeInTheDocument())
    })

    describe('the "N comments sent" line', () => {
      const delivered = { ok: true, json: async () => ({ ok: true }) } as never
      const refused = { ok: false, status: 409, json: async () => ({}) } as never
      const sentLine = () => screen.queryByTestId('file-popout-comments-sent')
      const refusal = () => screen.queryByText(commentsRefusedCopy(i18nT('pages.chat.sessionMessageCard.this_session')))
      // The hook takes the line down after 5 s; hold that one timer so the
      // line's presence here depends only on the sends, not on how long the test
      // runs. Every other timer runs as usual (the panel and waitFor need them).
      beforeEach(() => {
        const realSetTimeout = globalThis.setTimeout
        const held = vi.spyOn(globalThis, 'setTimeout').mockImplementation(((fn: () => void, ms?: number, ...rest: unknown[]) =>
          ms === 5000 ? (0 as never) : realSetTimeout(fn, ms, ...rest)) as typeof setTimeout)
        onTestFinished(() => { held.mockRestore() })
      })
      /** One delivered Submit All of the seeded comment, its line on screen. */
      const deliverFirst = async () => {
        vi.mocked(api.sendChat).mockResolvedValueOnce(delivered)
        mount(query('chat-1'))
        expect(await screen.findByText('needs a citation')).toBeInTheDocument()
        await act(async () => { fireEvent.click((await submitAll())[0]) })
        await waitFor(() => expect(sentLine()).toHaveTextContent(commentsSentCopy(1)))
      }

      it('FilePopoutFrame: a delivered send says how many comments were sent', async () => {
        await deliverFirst()
        expect(sentLine()).toHaveAttribute('role', 'status')
        expect(sentLine()).toHaveAttribute('aria-live', 'polite')
      })

      it('FilePopoutFrame: in full screen, a delivered send says how many comments were sent', async () => {
        seed({ [popoutEntry('chat-9')]: [{ id: 'c1', anchor: 'beta', text: 'needs a citation' }] })
        vi.mocked(api.sendChat).mockResolvedValueOnce(delivered)
        mount(query('chat-9'))
        expect(await screen.findByText('needs a citation')).toBeInTheDocument()
        fireEvent.click(screen.getAllByTestId('markdown-panel-more-options')[0])
        fireEvent.click(screen.getByText(i18nT('components.markdownPanel.full_screen')))
        const dialog = await screen.findByRole('dialog')
        await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: new RegExp(i18nT('components.commentOverlay.submit_all')) })) })
        await waitFor(() => expect(within(dialog).getByTestId('file-popout-comments-sent')).toHaveTextContent(commentsSentCopy(1)))
      })

      it('FilePopoutFrame: a refused send after a delivered one shows the refusal and not the earlier line', async () => {
        await deliverFirst()
        await addComment('gamma', 'and here')
        vi.mocked(api.sendChat).mockResolvedValueOnce(refused)
        await act(async () => { fireEvent.click((await submitAll())[0]) })
        await waitFor(() => expect(refusal()).toBeInTheDocument())
        expect(sentLine()).not.toBeInTheDocument()
      })

      it('FilePopoutFrame: dismissing that refusal does not bring back the earlier line', async () => {
        await deliverFirst()
        await addComment('gamma', 'and here')
        vi.mocked(api.sendChat).mockResolvedValueOnce(refused)
        await act(async () => { fireEvent.click((await submitAll())[0]) })
        await waitFor(() => expect(refusal()).toBeInTheDocument())
        fireEvent.click(screen.getByRole('button', { name: i18nT('components.errorNotice.dismiss') }))
        await waitFor(() => expect(refusal()).not.toBeInTheDocument())
        expect(sentLine()).not.toBeInTheDocument()
      })

      it('FilePopoutFrame: a new send takes the earlier line down as it starts', async () => {
        await deliverFirst()
        await addComment('gamma', 'and here')
        vi.mocked(api.sendChat).mockReturnValueOnce(new Promise(() => {}) as never)
        await act(async () => { fireEvent.click((await submitAll())[0]) })
        await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(2))
        expect(sentLine()).not.toBeInTheDocument()
      })
    })

    it('offers no comments in a window opened without a chat', async () => {
      seed({ [NOTE]: [{ id: 's1', anchor: 'alpha', text: 'from the side panel' }] })
      mount('path=%2Fw%2Fnotes.md')
      expect(await screen.findByText(/alpha beta gamma/)).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: new RegExp(i18nT('components.commentOverlay.submit_all')) })).not.toBeInTheDocument()
      expect(screen.queryByText('from the side panel')).not.toBeInTheDocument()
      expect(screen.queryByText('needs a citation')).not.toBeInTheDocument()
    })

    describe("closing from the panel's close or the browser's", () => {
      const COMPOSER_DRAFT = `mc-comment-composer-draft:${popoutEntry('chat-1')}`
      const discardPrompt = () => screen.queryByText(i18nT('components.markdownPanel.discard_unsaved_comment'))
      /** The panel's own close, which calls the window's: Escape from outside
       *  any field (the embedded panel has no Close button of its own). */
      const pressClose = () => {
        pressMouse(document.body)
        act(() => { (document.activeElement as HTMLElement | null)?.blur() })
        fireEvent.keyDown(document, { key: 'Escape' })
      }
      /** The panel's close: the window asks, and Cancel keeps it open. */
      const closeAsksAndCancel = async () => {
        pressClose()
        expect(await screen.findByText(i18nT('components.markdownPanel.discard_unsaved_comment'))).toBeInTheDocument()
        fireEvent.click(screen.getByRole('button', { name: i18nT('components.confirmDialog.cancel') }))
        await waitFor(() => expect(discardPrompt()).not.toBeInTheDocument())
        expect(closeSelf).not.toHaveBeenCalled()
      }
      /** The panel's close: the window closes without asking. */
      const closesUnasked = async () => {
        pressClose()
        await waitFor(() => expect(closeSelf).toHaveBeenCalledTimes(1))
        expect(discardPrompt()).not.toBeInTheDocument()
      }
      /** Select `word` and type `text` into the comment box, without adding it. */
      const typeComment = async (word: string, text: string) => {
        const node = (await screen.findByText(/alpha beta gamma/)).firstChild as Text
        const start = node.data.indexOf(word)
        const range = document.createRange()
        range.setStart(node, start)
        range.setEnd(node, start + word.length)
        window.getSelection()!.removeAllRanges()
        window.getSelection()!.addRange(range)
        fireEvent.mouseUp(document)
        fireEvent.change(await screen.findByLabelText(i18nT('components.selectionToolbar.comment_input')), { target: { value: text } })
      }

      it('with nothing typed, closes without asking', async () => {
        mount(query('chat-1'))
        expect(await screen.findByText('needs a citation')).toBeInTheDocument()
        expect(closeAsks()).toBe(false)
        await closesUnasked()
      })

      describe('when the pending comments could not be saved', () => {
        let orig: typeof Storage.prototype.setItem
        beforeEach(() => {
          orig = Storage.prototype.setItem
          Storage.prototype.setItem = function (this: Storage, k: string, v: string) {
            if (k === 'mc-comment-drafts') throw new DOMException('full', 'QuotaExceededError')
            return orig.call(this, k, v)
          }
        })
        afterEach(() => { Storage.prototype.setItem = orig })

        it('asks before closing, from the panel and from the browser', async () => {
          mount(query('chat-1'))
          await addComment('gamma', 'only in memory')
          expect(storedTexts(popoutEntry('chat-1'))).toEqual(['needs a citation'])
          expect(closeAsks()).toBe(true)
          await closeAsksAndCancel()
        })

        it('closes without asking again once a later save succeeds', async () => {
          mount(query('chat-1'))
          await addComment('gamma', 'only in memory')
          Storage.prototype.setItem = orig
          await addComment('alpha', 'saved now')
          expect(storedTexts(popoutEntry('chat-1'))).toEqual(['needs a citation', 'only in memory', 'saved now'])
          expect(closeAsks()).toBe(false)
          await closesUnasked()
        })
      })

      it("does not ask over the side panel's unadded drafts its opener's sessionStorage copy carries", async () => {
        // `window.open` with an opener copies the main window's sessionStorage,
        // so its side panel's drafts for this file arrive under the file path.
        sessionStorage.setItem(`mc-comment-composer-draft:${NOTE}`, JSON.stringify({ '6|gamma': 'side panel thought' }))
        sessionStorage.setItem(imageBoxDraftStoreKey(NOTE), JSON.stringify({
          [`0|${IMAGE_BOX_DRAFT_SLOT}`]: serializeImageBoxDraft({ src: 'states/fully-configured.png', x: 0.1, y: 0.1, w: 0.5, h: 0.5 }, 'side panel box'),
        }))
        mount(query('chat-1'))
        expect(await screen.findByText('needs a citation')).toBeInTheDocument()
        expect(closeAsks()).toBe(false)
        await closesUnasked()
      })

      it('asks over a comment typed and not added, restored after a reload with no box open', async () => {
        const first = mount(query('chat-1'))
        await typeComment('gamma', 'half a thought')
        expect(sessionStorage.getItem(COMPOSER_DRAFT)).toContain('half a thought')
        first.unmount()
        // A reload: this window's memory goes, its sessionStorage stays.
        window.getSelection()!.removeAllRanges()
        __resetComposerDraftsForTests()

        mount(query('chat-1'))
        expect(await screen.findByText('needs a citation')).toBeInTheDocument()
        expect(screen.queryByLabelText(i18nT('components.selectionToolbar.comment_input'))).not.toBeInTheDocument()
        expect(closeAsks()).toBe(true)
        await closeAsksAndCancel()
        pressClose()
        fireEvent.click(await screen.findByRole('button', { name: i18nT('components.markdownPanel.discard_comment_button') }))
        await waitFor(() => expect(closeSelf).toHaveBeenCalledTimes(1))
      })

      it('keeps the passage draft when the window cancels its final close prompt', async () => {
        sessionStorage.setItem(COMPOSER_DRAFT, JSON.stringify({ '6|gamma': 'half a thought' }))
        mount(query('chat-1'))
        expect(await screen.findByText('needs a citation')).toBeInTheDocument()
        typeInstruction('be brief')

        pressClose()
        fireEvent.click(await screen.findByRole('button', { name: i18nT('components.markdownPanel.discard_comment_button') }))
        // FilePopoutFrame still has the overall instruction to guard.
        const cancels = await screen.findAllByRole('button', { name: i18nT('components.confirmDialog.cancel') })
        fireEvent.click(cancels[cancels.length - 1])

        expect(closeSelf).not.toHaveBeenCalled()
        expect(sessionStorage.getItem(COMPOSER_DRAFT)).toContain('half a thought')
        // Keep this test's intentionally retained instruction out of the next case.
        fireEvent.change(instruction()!, { target: { value: '' } })
      })

      it('asks over a stored image box comment whose image has not loaded, and Cancel keeps it', async () => {
        disk = { text: 'alpha beta gamma\n\n![Fully configured](states/fully-configured.png)\n', status: 200 }
        const stored = JSON.stringify({
          [`0|${IMAGE_BOX_DRAFT_SLOT}`]: serializeImageBoxDraft({ src: 'states/fully-configured.png', x: 0.1, y: 0.1, w: 0.5, h: 0.5 }, 'boxed thought'),
        })
        sessionStorage.setItem(imageBoxDraftStoreKey(popoutEntry('chat-1')), stored)
        mount(query('chat-1'))
        // The image never loads, so the box is not on screen for the panel to ask about.
        expect(await screen.findByRole('img', { name: 'Fully configured' })).toBeInTheDocument()
        expect(closeAsks()).toBe(true)

        await closeAsksAndCancel()
        expect(sessionStorage.getItem(imageBoxDraftStoreKey(popoutEntry('chat-1')))).toContain('boxed thought')
      })

      it("asks once, not twice, when the panel's close has asked about a typed image box comment", async () => {
        disk = { text: 'alpha beta gamma\n\n![Fully configured](states/fully-configured.png)\n', status: 200 }
        // The box layer measures the image's offset box, which jsdom leaves at 0.
        for (const [k, v] of Object.entries({ offsetLeft: 0, offsetTop: 0, offsetWidth: 400, offsetHeight: 200 })) {
          const was = Object.getOwnPropertyDescriptor(HTMLElement.prototype, k)
          Object.defineProperty(HTMLElement.prototype, k, { configurable: true, get: () => v })
          onTestFinished(() => { if (was) Object.defineProperty(HTMLElement.prototype, k, was) })
        }
        mount(query('chat-1'))
        const img = await screen.findByRole('img', { name: 'Fully configured' })
        fireEvent.load(img)
        img.getBoundingClientRect = () => ({ left: 100, top: 50, width: 400, height: 200, right: 500, bottom: 250, x: 100, y: 50, toJSON: () => ({}) }) as DOMRect
        await waitFor(() => expect(document.querySelector('[data-image-comment-layer]')).not.toBeNull())
        fireEvent.pointerDown(img, { clientX: 200, clientY: 100, pointerId: 1, button: 0 })
        fireEvent.pointerMove(window, { clientX: 400, clientY: 200, pointerId: 1 })
        fireEvent.pointerUp(window, { clientX: 400, clientY: 200, pointerId: 1 })
        fireEvent.click(img)
        fireEvent.change(await screen.findByLabelText(i18nT('components.commentOverlay.comment_on_the_boxed_area')), { target: { value: 'typed' } })
        expect(closeAsks()).toBe(true)

        // The panel asks about the box and its discard clears the stored text,
        // so the window does not ask again. The panel's prompt stays mounted
        // through its exit animation, so its leaving is waited for.
        pressClose()
        fireEvent.click(await screen.findByRole('button', { name: i18nT('components.markdownPanel.discard_comment_button') }))
        await waitFor(() => expect(closeSelf).toHaveBeenCalledTimes(1))
        await waitFor(() => expect(discardPrompt()).not.toBeInTheDocument())
      })

      it('asks while Submit All is out, and after a refusal hands the instruction back; not after a delivered send', async () => {
        seed({ [popoutEntry('chat-8')]: [{ id: 'c1', anchor: 'beta', text: 'needs a citation' }] })
        let answer!: (r: unknown) => void
        vi.mocked(api.sendChat).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
        mount(query('chat-8'))
        expect(await screen.findByText('needs a citation')).toBeInTheDocument()
        typeInstruction('be brief')
        await act(async () => { fireEvent.click((await submitAll())[0]) })
        await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
        // Submit All has emptied the box: the send is the instruction's only copy.
        expect(instruction()).toBeNull()
        expect(closeAsks()).toBe(true)
        await closeAsksAndCancel()

        await act(async () => { answer({ ok: false, status: 409, json: async () => ({}) }) })
        await waitFor(() => expect(instruction()).toHaveValue('be brief'))
        await waitFor(() => expect(closeAsks()).toBe(true))
        await closeAsksAndCancel()

        vi.mocked(api.sendChat).mockResolvedValueOnce({ ok: true, json: async () => ({ ok: true }) } as never)
        await act(async () => { fireEvent.click((await submitAll())[0]) })
        await waitFor(() => expect(screen.queryByText('needs a citation')).not.toBeInTheDocument())
        await waitFor(() => expect(closeAsks()).toBe(false))
        await closesUnasked()
      })

      it('asks over a typed overall instruction and an open inline edit; not once the edit is cancelled', async () => {
        seed({ [popoutEntry('chat-9')]: [{ id: 'c1', anchor: 'beta', text: 'needs a citation' }] })
        mount(query('chat-9'))
        expect(await screen.findByText('needs a citation')).toBeInTheDocument()
        typeInstruction('be brief')
        expect(closeAsks()).toBe(true)
        await closeAsksAndCancel()
        // Closing the box discards the instruction.
        toggleInstruction()
        await waitFor(() => expect(closeAsks()).toBe(false))

        // An open edit: the browser's close asks. (The panel's close does not
        // reach one: Escape in the row cancels the edit, and leaving the row
        // saves it.)
        fireEvent.click(screen.getByRole('button', { name: 'needs a citation' }))
        const row = screen.getByLabelText(i18nT('components.commentsSidebar.edit_comment_2'))
        expect(row).toHaveFocus()
        expect(closeAsks()).toBe(true)
        fireEvent.keyDown(row, { key: 'Escape' })
        expect(await screen.findByRole('button', { name: 'needs a citation' })).toBeInTheDocument()
        expect(closeAsks()).toBe(false)
        await closesUnasked()
      })
    })
  })

  it('holding the only copy of a file deleted on disk, the window asks before closing and keeps it through a redaction change', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    renderIn(<FilePopoutFrame />, '/popout/file?path=%2Fw%2Fmain.py&sid=chat-1', undefined, qc)
    await screen.findByTestId('code-editor')
    expect(closeAsks()).toBe(false)

    disk = { text: '', status: 404 }
    fireEvent.click(screen.getAllByTestId('markdown-panel-more-options')[0])
    fireEvent.click(await screen.findByTitle(i18nT('components.markdownPanel.refresh_file_re_read_from_disk')))
    await waitFor(() => expect(closeAsks()).toBe(true))

    act(() => { purgeDocumentBodiesForRedactionChange(qc) })
    expect(screen.getByTestId('code-editor')).toHaveValue('print(1)\n')
    expect(closeAsks()).toBe(true)
  })
})
