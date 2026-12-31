import { describe, it, expect, vi, beforeEach } from 'vitest'
import { StrictMode } from 'react'
import { render, act, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import type { RootState } from '../store'
import type { ChatMessage } from '../types'

/* Equivalence pins for the shared queue-action recipe extracted in #5891.
 *
 * These assert the recipe ITSELF, at the seam both hosts now call, so a later
 * change to one host cannot quietly re-fork it. The per-host wiring is pinned
 * separately: ChatPage in ChatPageW3Coverage.test.tsx / ChatPageCoverage.test.tsx,
 * ChatPane in ChatPane.queueEdit.test.tsx and ChatPane.queueActions.test.tsx.
 *
 * Mutation checks (each makes a test below RED):
 *  - drop the `if (!trimmed) return` guard        -> "refuses a blank edit"
 *  - drop the `if (!slot) return` guard           -> "does nothing without a slot"
 *  - drop the optimistic dispatch from onCancel   -> "removes the card optimistically"
 *  - build reorder from visibleQueued not allQueued -> "submits the FULL order"
 *  - never add to pendingIds                      -> "latches the card while in flight"
 *  - release the latch only on success            -> "releases the latch on failure"
 */

const deferred = () => {
  let resolve!: (v?: unknown) => void
  let reject!: (e?: unknown) => void
  const promise = new Promise<unknown>((res, rej) => { resolve = res as typeof resolve; reject = rej })
  return { promise, resolve, reject }
}

const apiMocks = vi.hoisted(() => ({
  cancelQueuedMessage: vi.fn(),
  editQueuedMessage: vi.fn(),
  holdQueuedMessageEdit: vi.fn(),
  interruptSlot: vi.fn(),
  reorderQueuedMessages: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: apiMocks }))

import { useQueuedMessageActions, queuedSendStash, type QueuedMessageActions } from '../hooks/useQueuedMessageActions'
import { DICTATION_NOTE, _resetDictationProvenance, isDictated } from '../chat-core/composer/dictationProvenance'

const queued = (queueId: string, content: string): ChatMessage =>
  ({ role: 'queued', content, cls: 'msg msg-queued', ts: '', meta: { queueId } }) as ChatMessage

function makeStore(slot: string, rows: ChatMessage[]) {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      chat: { activeSlot: slot, messages: rows, slotMessages: {} },
    } as unknown as Partial<RootState>,
  })
}

/** Render the hook with the host-supplied inputs and expose its result. */
function renderActions(opts: {
  slot?: string | null
  rows?: ChatMessage[]
  /** Rows QueueStack would draw. Defaults to every row (all interactive). */
  visible?: ChatMessage[]
  restoreDraft?: (text: string, files: string[], aliases?: Record<string, string[]>) => void
  stagedFiles?: () => readonly string[]
  project?: () => string | undefined
}) {
  const rows = opts.rows ?? [queued('q1', 'run the tests'), queued('q2', 'then deploy')]
  const slot = opts.slot === undefined ? 'chat-1' : opts.slot
  const store = makeStore(slot ?? 'chat-1', rows)
  let actions: QueuedMessageActions | null = null

  function Probe({ queue }: { queue: ChatMessage[] }) {
    actions = useQueuedMessageActions({
      slot,
      allQueued: queue,
      visibleQueued: opts.visible ?? queue,
      restoreDraft: opts.restoreDraft,
      stagedFiles: opts.stagedFiles,
      project: opts.project,
    })
    return null
  }
  const wrap = (queue: ChatMessage[]) => <Provider store={store}><Probe queue={queue} /></Provider>
  const view = render(wrap(rows))
  return {
    store,
    get: () => actions!,
    slot,
    /** Re-render as the host would once a server frame changed the queue. */
    setQueue: (next: ChatMessage[]) => view.rerender(wrap(next)),
  }
}

const queueIdsIn = (store: ReturnType<typeof makeStore>) =>
  (store.getState() as RootState).chat.messages.filter(m => m.role === 'queued').map(m => m.meta?.queueId)

beforeEach(() => {
  vi.clearAllMocks()
  // Module-level store: entries would otherwise leak across tests (and across
  // reused queue ids like 'q1'), making the suite order-dependent.
  queuedSendStash.clear()
  _resetDictationProvenance()
  for (const fn of Object.values(apiMocks)) fn.mockResolvedValue({ ok: true })
})

describe('useQueuedMessageActions — cancel', () => {
  it('hands the card text to the host composer, removes the card optimistically, and tells the server', async () => {
    const restoreDraft = vi.fn()
    const { get, store } = renderActions({ restoreDraft })
    await act(async () => { get().onCancel('q1') })
    // Plain text round-trips the parser unchanged, with nothing to re-stage.
    expect(restoreDraft).toHaveBeenCalledWith('run the tests', [], undefined)
    expect(apiMocks.cancelQueuedMessage).toHaveBeenCalledWith('chat-1', 'q1')
    // Optimistic: the card is gone without waiting for the WS echo.
    expect(queueIdsIn(store)).toEqual(['q2'])
  })

  it('restores the pre-send composer state from the queue-id stash — typed text AND files', async () => {
    // The card content is the LLM-facing serialization; the stash record is
    // what the user actually composed. A hit restores the raw text and
    // re-stages the files — lossless even for a spaced path no parser could
    // reconstruct from the wire text.
    const spaced = '/Users/me/Desktop/My Report.pdf'
    const sent = 'summarize this\n[attached_file 1] /Users/me/Desktop/My Report.pdf'
    const restoreDraft = vi.fn()
    const rows = [queued('q1', sent)]
    queuedSendStash.set('q1', { raw: 'summarize this', files: [spaced], sent })
    const { get } = renderActions({ rows, restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledWith('summarize this', [spaced], undefined)
    // Consumed: a record restores exactly once.
    expect(queuedSendStash.has('q1')).toBe(false)
  })

  it('without a stash, a card ending in the note text is restored verbatim and marks nothing', async () => {
    // A reload or another tab leaves no record of provenance, and the same
    // words could be ones the user typed, so nothing is inferred from them.
    const restoreDraft = vi.fn()
    const rows = [queued('q1', `book the room\n\n${DICTATION_NOTE}`)]
    const { get } = renderActions({ rows, restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledWith(`book the room\n\n${DICTATION_NOTE}`, [], undefined)
    expect(isDictated('chat-1')).toBe(false)
  })

  it('a stash hit for a dictated send restores the typed text and the provenance it recorded', async () => {
    const sent = `book the room\n\n${DICTATION_NOTE}`
    const restoreDraft = vi.fn()
    queuedSendStash.set('q1', { raw: 'book the room', files: [], sent, dictated: true })
    const { get } = renderActions({ rows: [queued('q1', sent)], restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledWith('book the room', [], undefined)
    expect(isDictated('chat-1')).toBe(true)
  })

  it('a typed card restores no provenance', async () => {
    const restoreDraft = vi.fn()
    const { get } = renderActions({ restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(isDictated('chat-1')).toBe(false)
  })

  it('without a stash, the row\'s own meta.quote is restored as the quote and its block comes off the text', async () => {
    const quote = { role: 'assistant' as const, text: 'the quoted reply', ts: 't1' }
    const sent = '> the quoted reply\n> — quoting an earlier message from the assistant\n\nwhy?'
    const restoreDraft = vi.fn()
    const row = queued('q1', sent)
    const rows = [{ ...row, meta: { ...(row.meta ?? {}), quote } }]
    const { get } = renderActions({ rows, restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledWith('why?', [], undefined, quote)
  })

  it('a row whose text was edited past its quote block restages no quote from the stale record', async () => {
    const quote = { role: 'assistant' as const, text: 'the quoted reply', ts: 't1' }
    const restoreDraft = vi.fn()
    const row = queued('q1', 'why?')
    const rows = [{ ...row, meta: { ...(row.meta ?? {}), quote } }]
    const { get } = renderActions({ rows, restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledWith('why?', [], undefined)
  })

  it('a stash hit hands the consumed whole-message quote back, so the host restages the card', async () => {
    const quote = { role: 'assistant' as const, text: 'the quoted reply', ts: 't1' }
    const sent = '> the quoted reply\n> — quoting an earlier message from the assistant\n\nwhy?'
    const restoreDraft = vi.fn()
    const rows = [queued('q1', sent)]
    queuedSendStash.set('q1', { raw: 'why?', files: [], sent, quote })
    const { get } = renderActions({ rows, restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledWith('why?', [], undefined, quote)
  })

  it('a stash hit hands the alias map back so restored mentions stay reconciled (fork GPT review)', async () => {
    // Restoring text + files WITHOUT the recorded aliases re-created the
    // pre-fix stuck chip: the restored mention was invisible to the
    // reconciliation, so hand-deleting it left a stale chip the next send
    // silently re-attached.
    const sent = 'check\n[attached_file 1] /repo/src/main.ts'
    const aliases = { '/repo/src/main.ts': ['@src/main.ts'] }
    const restoreDraft = vi.fn()
    const rows = [queued('q1', sent)]
    queuedSendStash.set('q1', { raw: 'check @src/main.ts', files: ['/repo/src/main.ts'], sent, aliases })
    const { get } = renderActions({ rows, restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledWith('check @src/main.ts', ['/repo/src/main.ts'], aliases)
  })

  it('an entry edited after send fails the `sent` guard and falls to the parser', async () => {
    // Same queue id, different content: restoring the pre-edit stash would
    // silently discard the edit, so the edited text must win.
    const restoreDraft = vi.fn()
    const rows = [queued('q1', 'actually, deploy instead')]
    queuedSendStash.set('q1', { raw: 'summarize this', files: ['/tmp/a.pdf'], sent: 'summarize this\n[attached_file 1] /tmp/a.pdf' })
    const { get } = renderActions({ rows, restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledWith('actually, deploy instead', [], undefined)
  })

  it('a foreign card (no stash record) decomposes producer markers via the parser', async () => {
    // Reload/another tab: no record exists, but a provably-lossless own-line
    // marker still comes back as typed text + a re-staged file.
    const restoreDraft = vi.fn()
    const rows = [queued('q1', 'summarize the report\n[attached_file 1] /tmp/report.docx')]
    const { get } = renderActions({ rows, restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledWith('summarize the report', ['/tmp/report.docx'], undefined)
  })

  it('a foreign card carrying the entry\'s attachment list restores a spaced path whole', async () => {
    // After a reload (or on another tab) there is no stash, but the row's
    // `meta.files` is the server's echo of the entry's own list — so the
    // parser claims the own-line marker by exact text, spaces included, and
    // the chip comes back instead of a truncated `/Users/me/Desktop/My` or
    // the marker sitting in the composer verbatim.
    const spaced = '/Users/me/Desktop/My Report.pdf'
    const sent = `summarize this\n[attached_file 1] ${spaced}`
    const restoreDraft = vi.fn()
    const rows = [{ ...queued('q1', sent), meta: { queueId: 'q1', files: [spaced] } } as ChatMessage]
    const { get } = renderActions({ rows, restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledWith('summarize this', [spaced], undefined)
  })

  it('the same foreign card WITHOUT the list keeps the marker verbatim (legacy entry)', async () => {
    const spaced = '/Users/me/Desktop/My Report.pdf'
    const sent = `summarize this\n[attached_file 1] ${spaced}`
    const restoreDraft = vi.fn()
    const { get } = renderActions({ rows: [queued('q1', sent)], restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledWith(sent, [], undefined)
  })

  it('a foreign card with an inline mention restores the mention, the chip and its alias (#14617)', async () => {
    // After a reload there is no stash. The row's list proves the inline
    // marker's path, so the composer gets a readable mention instead of raw
    // wire text, the file re-stages, and the alias rides along so the chip
    // and the mention stay reconciled the way a picked file's do.
    const sent = 'check [attached_file 1] /repo/a.txt\u200a, please'
    const restoreDraft = vi.fn()
    const rows = [{ ...queued('q1', sent), meta: { queueId: 'q1', files: ['/repo/a.txt'] } } as ChatMessage]
    const { get } = renderActions({ rows, restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledWith('check @a.txt, please', ['/repo/a.txt'], { '/repo/a.txt': ['@a.txt'] })
  })

  it('spells a restored mention past the files the host composer already stages', async () => {
    // The restore merges into the host composer, so the host's staged files
    // count when the parser picks a suffix: `@a.txt` would collide with the
    // staged `/repo/x/a.txt` on the next send.
    const sent = 'against [attached_file 1] /repo/y/a.txt'
    const restoreDraft = vi.fn()
    const rows = [{ ...queued('q1', sent), meta: { queueId: 'q1', files: ['/repo/y/a.txt'] } } as ChatMessage]
    const { get } = renderActions({ rows, restoreDraft, stagedFiles: () => ['/repo/x/a.txt'] })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledWith('against @y/a.txt', ['/repo/y/a.txt'], { '/repo/y/a.txt': ['@y/a.txt'] })
  })

  it('spells a restored mention of a project file relative to the host project', async () => {
    // The host composer revives a chip on undo only for the project-relative
    // spelling, so the hook reads the host's project at cancel time.
    const sent = 'check [attached_file 1] /repo/main/src/a.ts'
    const restoreDraft = vi.fn()
    const rows = [{ ...queued('q1', sent), meta: { queueId: 'q1', files: ['/repo/main/src/a.ts'] } } as ChatMessage]
    const { get } = renderActions({ rows, restoreDraft, project: () => '/repo/main' })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledWith('check @src/a.ts', ['/repo/main/src/a.ts'], { '/repo/main/src/a.ts': ['@src/a.ts'] })
  })

  it('an entry edited to drop its first attachment restores the renumbered survivor from the replaced list', async () => {
    // Two attachments; the edit removed marker 1, so the server renumbered
    // the survivor to 1 and pruned the list to match, and the `queue_edit`
    // frame replaced the row's list. The stash misses on `sent`, and the
    // parser's exact-line claim must be made against the CURRENT list --
    // the pre-edit list would index nothing and drop the chip.
    const other = '/tmp/other.txt'
    const spaced = '/Users/me/Desktop/My Report.pdf'
    const sent = `[attached_file 1] ${other}\n[attached_file 2] ${spaced}`
    const edited = `[attached_file 1] ${spaced}`
    const restoreDraft = vi.fn()
    const rows = [{ ...queued('q1', edited), meta: { queueId: 'q1', files: [spaced] } } as ChatMessage]
    queuedSendStash.set('q1', { raw: '', files: [other, spaced], sent })
    const { get } = renderActions({ rows, restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledWith('', [spaced], undefined)
  })

  it('the stash still wins over the row list — it holds the typed text itself', async () => {
    const spaced = '/Users/me/Desktop/My Report.pdf'
    const sent = `see @My Report.pdf please`
    const wire = `see [attached_file 1] ${spaced} please`
    const restoreDraft = vi.fn()
    const rows = [{ ...queued('q1', wire), meta: { queueId: 'q1', files: [spaced] } } as ChatMessage]
    queuedSendStash.set('q1', { raw: sent, files: [spaced], sent: wire })
    const { get } = renderActions({ rows, restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledWith(sent, [spaced], undefined)
  })

  it('restores nothing when the host supplies no composer sink', async () => {
    const { get, store } = renderActions({})
    await act(async () => { get().onCancel('q1') })
    expect(apiMocks.cancelQueuedMessage).toHaveBeenCalledWith('chat-1', 'q1')
    expect(queueIdsIn(store)).toEqual(['q2'])
  })

  it('cancels a card the host draws no button for, without restoring an empty body', async () => {
    const restoreDraft = vi.fn()
    const rows = [queued('q1', ''), queued('q2', 'then deploy')]
    const { get } = renderActions({ rows, restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).not.toHaveBeenCalled()
    expect(apiMocks.cancelQueuedMessage).toHaveBeenCalledWith('chat-1', 'q1')
  })
})

describe('useQueuedMessageActions — cancel of a server-written entry', () => {
  const serverWritten = (queueId: string, kind: string, content: string): ChatMessage =>
    ({ role: 'queued', content, cls: 'msg msg-queued', ts: '', meta: { queueId, kind } }) as ChatMessage
  const WAKE_TEXT = '[Webhook wake]\nresource changed: crux://reviews/CR-9\n[End of webhook wake]'

  /** A host composer holding a half-typed draft; a restore merges into it. */
  function composer() {
    const box = { draft: 'half-typed reply' }
    const restoreDraft = vi.fn((text: string) => { box.draft = `${text}\n${box.draft}` })
    return { box, restoreDraft }
  }

  it('a held sign-in put-back is cancelled without a restore, since its row stays', async () => {
    const restoreDraft = vi.fn()
    const { get } = renderActions({ rows: [{ ...queued('q1', 'held'), meta: { queueId: 'q1', written: true, withdrawable: true } } as ChatMessage], restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).not.toHaveBeenCalled()
  })

  it.each([
    ['resource_wake', WAKE_TEXT],
    ['mcp_app_message', '[MCP app message from "demo"]\nclicked\n[End of MCP app message]'],
    ['webhook_message', '[Webhook message from "CI"]\nOutside text.\n\nBuild failed\n[End of webhook message]'],
  ])('a queued %s is cancelled on the server and leaves the composer draft exactly as it was', async (kind, text) => {
    const { box, restoreDraft } = composer()
    const rows = [serverWritten('q1', kind, text), queued('q2', 'then deploy')]
    const { get, store } = renderActions({ rows, restoreDraft })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).not.toHaveBeenCalled()
    expect(box.draft).toBe('half-typed reply')
    expect(apiMocks.cancelQueuedMessage).toHaveBeenCalledWith('chat-1', 'q1')
    expect(queueIdsIn(store)).toEqual(['q2'])
  })

  // The two hosts that draw the queue: ChatPane hands only a draft sink; the chat
  // page's busy controls (busyTurnControls.ts) also hand staged files and a project.
  it.each([
    ['ChatPane', {}],
    ['the chat page busy controls', { stagedFiles: () => ['a.txt'], project: () => '/p' }],
  ])('%s: cancelling a queued decision card answer leaves the draft exactly as it was', async (_host, extra) => {
    const { box, restoreDraft } = composer()
    const answer = {
      role: 'queued', content: '[Decision card: Which page?] Go with B', cls: 'msg msg-queued', ts: '',
      meta: { queueId: 'q1', decisionCardId: 'c'.repeat(32) },
    } as ChatMessage
    // Even a stash record under its id restores nothing: the words are the card's.
    queuedSendStash.set('q1', { raw: 'Go with B', sent: answer.content, files: [] } as never)
    const { get, store } = renderActions({ rows: [answer, queued('q2', 'then deploy')], restoreDraft, ...extra })
    await act(async () => { get().onCancel('q1') })
    expect(restoreDraft).not.toHaveBeenCalled()
    expect(box.draft).toBe('half-typed reply')
    // The server's cancel is what opens the card again (test_decision_cards_busy.py).
    expect(apiMocks.cancelQueuedMessage).toHaveBeenCalledWith('chat-1', 'q1')
    expect(queueIdsIn(store)).toEqual(['q2'])
  })

  it('the person\'s own queued message still moves back into the composer on cancel', async () => {
    const { box, restoreDraft } = composer()
    const { get } = renderActions({ rows: [serverWritten('q1', 'resource_wake', WAKE_TEXT), queued('q2', 'then deploy')], restoreDraft })
    await act(async () => { get().onCancel('q2') })
    expect(restoreDraft).toHaveBeenCalledWith('then deploy', [], undefined)
    expect(box.draft).toBe('then deploy\nhalf-typed reply')
  })
})

describe('useQueuedMessageActions — edit', () => {
  it('trims, updates the card optimistically, and PATCHes the trimmed text', async () => {
    const { get, store } = renderActions({})
    await act(async () => { get().onEdit('q1', '  run the tests twice  ') })
    expect(apiMocks.editQueuedMessage).toHaveBeenCalledWith('chat-1', 'q1', 'run the tests twice', expect.any(String))
    const card = (store.getState() as RootState).chat.messages.find(m => m.meta?.queueId === 'q1')
    expect(card?.content).toBe('run the tests twice')
  })

  it('refuses a blank edit without touching the store or the server', () => {
    const { get, store } = renderActions({})
    act(() => { get().onEdit('q1', '   ') })
    expect(apiMocks.editQueuedMessage).not.toHaveBeenCalled()
    const card = (store.getState() as RootState).chat.messages.find(m => m.meta?.queueId === 'q1')
    expect(card?.content).toBe('run the tests')
  })

  // The server releases the editor's hold only once it stores the edit, so a
  // refused save releases it here; a stored one sends no release beside it.
  it('releases the editor hold when the save is refused, and only then', async () => {
    const { get } = renderActions({})
    await act(async () => { get().onEdit('q1', 'stored edit') })
    expect(apiMocks.holdQueuedMessageEdit).not.toHaveBeenCalled()
    apiMocks.editQueuedMessage.mockRejectedValueOnce(new Error('409'))
    await act(async () => { get().onEdit('q1', 'refused edit') })
    await waitFor(() => expect(apiMocks.holdQueuedMessageEdit).toHaveBeenCalledWith('chat-1', 'q1', false, expect.any(String)))
  })

  // A close must not reach the server before its own open, or the late open
  // installs a hold no editor owns.
  it('sends a card close only after its open has finished', async () => {
    let finishOpen: (v: unknown) => void = () => {}
    apiMocks.holdQueuedMessageEdit.mockImplementationOnce(() => new Promise(r => { finishOpen = r }))
    const { get } = renderActions({})
    act(() => { get().onEditOpen('q1', true); get().onEditOpen('q1', false) })
    const holder = apiMocks.holdQueuedMessageEdit.mock.calls[0][3]
    expect(apiMocks.holdQueuedMessageEdit.mock.calls).toEqual([['chat-1', 'q1', true, holder]])
    await act(async () => { finishOpen({ ok: true }) })
    await waitFor(() => expect(apiMocks.holdQueuedMessageEdit.mock.calls).toEqual([['chat-1', 'q1', true, holder], ['chat-1', 'q1', false, holder]]))
  })

  // The server keeps an entry held while ANY editor holds it, so each editor
  // (a tab, a pane) names itself: a close or save in one releases only its own.
  it('names one holder per hook instance on every hold, release and save', async () => {
    const first = renderActions({})
    await act(async () => { first.get().onEditOpen('q1', true) })
    await act(async () => { first.get().onEdit('q1', 'stored edit') })
    apiMocks.editQueuedMessage.mockRejectedValueOnce(new Error('409'))
    await act(async () => { first.get().onEdit('q2', 'refused edit') })
    await waitFor(() => expect(apiMocks.holdQueuedMessageEdit).toHaveBeenCalledTimes(2))
    const holder = apiMocks.holdQueuedMessageEdit.mock.calls[0][3]
    expect(holder).toEqual(expect.any(String))
    expect(holder).not.toBe('')
    expect(apiMocks.holdQueuedMessageEdit.mock.calls).toEqual([['chat-1', 'q1', true, holder], ['chat-1', 'q2', false, holder]])
    expect(apiMocks.editQueuedMessage.mock.calls).toEqual([['chat-1', 'q1', 'stored edit', holder], ['chat-1', 'q2', 'refused edit', holder]])

    const second = renderActions({})
    await act(async () => { second.get().onEditOpen('q1', true) })
    const other = apiMocks.holdQueuedMessageEdit.mock.calls[2][3]
    expect(other).toEqual(expect.any(String))
    expect(other).not.toBe(holder)
  })

  // Moving from card A's editor to card B's: B's hold goes out first
  // (QueueStack sends it on the pencil's press), and A's release must not
  // overtake it, or the queue can run B's old words in between.
  it("sends card A's release only after card B's earlier hold has finished", async () => {
    let finishHold: (v: unknown) => void = () => {}
    apiMocks.holdQueuedMessageEdit.mockImplementationOnce(() => new Promise(r => { finishHold = r }))
    const { get } = renderActions({})
    act(() => { get().onEditOpen('q2', true); get().onEditOpen('q1', false) })
    const holder = apiMocks.holdQueuedMessageEdit.mock.calls[0][3]
    expect(apiMocks.holdQueuedMessageEdit.mock.calls).toEqual([['chat-1', 'q2', true, holder]])
    await act(async () => { finishHold({ ok: true }) })
    await waitFor(() => expect(apiMocks.holdQueuedMessageEdit.mock.calls).toEqual([['chat-1', 'q2', true, holder], ['chat-1', 'q1', false, holder]]))
  })
})

describe('useQueuedMessageActions — cancel all', () => {
  it('cancels every listed card once the server accepts it, one request per entry', async () => {
    const restoreDraft = vi.fn()
    const rows = [queued('q1', 'run the tests'), queued('q2', 'then deploy'), queued('q3', 'then tag')]
    const { get, store } = renderActions({ rows, restoreDraft })
    let failed: unknown[] | undefined
    await act(async () => { failed = await get().onCancelAll(['q1', 'q3']) })
    expect(failed).toEqual([])
    expect(apiMocks.cancelQueuedMessage.mock.calls).toEqual([['chat-1', 'q1'], ['chat-1', 'q3']])
    expect(queueIdsIn(store)).toEqual(['q2'])
    // Several messages merged into one draft is no draft anyone wrote.
    expect(restoreDraft).not.toHaveBeenCalled()
  })

  it('keeps a card whose cancel the server refused, and hands back the refusal', async () => {
    const refusal = new Error('409')
    apiMocks.cancelQueuedMessage
      .mockResolvedValueOnce({ ok: true })
      .mockRejectedValueOnce(refusal)
    queuedSendStash.set('q2', { raw: 'then deploy', files: [], sent: 'then deploy' })
    const { get, store } = renderActions({})
    let failed: unknown[] | undefined
    await act(async () => { failed = await get().onCancelAll(['q1', 'q2']) })
    // The stack names it: that message is still queued and will still run.
    expect(failed).toEqual([{ queueId: 'q2', reason: refusal }])
    await waitFor(() => expect(get().pendingIds.size).toBe(0))
    expect(queueIdsIn(store)).toEqual(['q2'])
    // Still queued, so a later single cancel can still restore it.
    expect(queuedSendStash.has('q2')).toBe(true)
  })

  it('drops each cancelled entry\'s send-time record, since nothing restores it', async () => {
    queuedSendStash.set('q1', { raw: 'run the tests', files: [], sent: 'run the tests' })
    queuedSendStash.set('q2', { raw: 'then deploy', files: [], sent: 'then deploy' })
    const { get } = renderActions({})
    await act(async () => { await get().onCancelAll(['q1', 'q2']) })
    expect(queuedSendStash.size).toBe(0)
  })

  it('skips an id that is no longer a card, one already in flight, and a repeat', async () => {
    const d = deferred()
    apiMocks.cancelQueuedMessage.mockReturnValueOnce(d.promise)
    const rows = [queued('q1', 'run the tests'), queued('q2', 'then deploy'), queued('q3', 'then tag')]
    const { get } = renderActions({ rows })
    act(() => { get().onCancel('q1') })
    await waitFor(() => expect(get().pendingIds.has('q1')).toBe(true))
    await act(async () => { get().onCancelAll(['q1', 'q2', 'q2', 'gone']) })
    expect(apiMocks.cancelQueuedMessage.mock.calls).toEqual([['chat-1', 'q1'], ['chat-1', 'q2']])
    await act(async () => { d.resolve({ ok: true }) })
  })

  it('cancels no hidden entry, even when its id is listed', async () => {
    const rows = [queued('q1', 'run the tests'), queued('sys', 'a sub-agent result')]
    const { get, store } = renderActions({ rows, visible: [rows[0]] })
    await act(async () => { get().onCancelAll(['q1', 'sys']) })
    expect(apiMocks.cancelQueuedMessage.mock.calls).toEqual([['chat-1', 'q1']])
    expect(queueIdsIn(store)).toEqual(['sys'])
  })

  it('sends no cancel for a card already in the conversation, and leaves it, unless it is held', async () => {
    const done = { ...queued('q1', 'run the tests'), meta: { queueId: 'q1', written: true } } as ChatMessage
    const held = { ...queued('q3', 'held'), meta: { queueId: 'q3', written: true, withdrawable: true } } as ChatMessage
    const rows = [done, queued('q2', 'then deploy'), held]
    const { get, store } = renderActions({ rows })
    await act(async () => { get().onCancelAll(['q1', 'q2', 'q3']) })
    expect(apiMocks.cancelQueuedMessage.mock.calls).toEqual([['chat-1', 'q2'], ['chat-1', 'q3']])
    expect(queueIdsIn(store)).toEqual(['q1'])
  })

  it('latches each card for its own request, and shows it until the server answers', async () => {
    const first = deferred()
    const second = deferred()
    apiMocks.cancelQueuedMessage.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)
    const { get, store } = renderActions({})
    act(() => { get().onCancelAll(['q1', 'q2']) })
    await waitFor(() => expect(get().pendingIds.has('q1')).toBe(true))
    expect(get().pendingIds.has('q2')).toBe(true)
    expect(queueIdsIn(store)).toEqual(['q1', 'q2'])
    await act(async () => { first.resolve({ ok: true }) })
    await waitFor(() => expect(get().pendingIds.has('q1')).toBe(false))
    expect(queueIdsIn(store)).toEqual(['q2'])
    expect(get().pendingIds.has('q2')).toBe(true)
    await act(async () => { second.reject(new Error('lost')) })
    await waitFor(() => expect(get().pendingIds.has('q2')).toBe(false))
    expect(queueIdsIn(store)).toEqual(['q2'])
  })
})

describe('useQueuedMessageActions — interrupt', () => {
  it('asks the server to interrupt that entry only, with no optimistic store change', async () => {
    const { get, store } = renderActions({})
    await act(async () => { get().onInterrupt('q2') })
    expect(apiMocks.interruptSlot).toHaveBeenCalledWith('chat-1', 'q2')
    expect(apiMocks.cancelQueuedMessage).not.toHaveBeenCalled()
    expect(queueIdsIn(store)).toEqual(['q1', 'q2'])
  })
})

describe('useQueuedMessageActions — reorder', () => {
  it('submits the FULL order so a hidden system delivery is not demoted', () => {
    // The delivery sits between the two cards and is never drawn. Submitting only
    // the visible ids would let the backend re-append it at the tail.
    const sys = queued('sys1', '[Subagent completion event] Agent X completed ✅')
    const rows = [queued('q1', 'run the tests'), sys, queued('q2', 'then deploy')]
    const { get } = renderActions({ rows, visible: [rows[0], rows[2]] })
    act(() => { get().onReorder('q1', 'later') })
    expect(apiMocks.reorderQueuedMessages).toHaveBeenCalledWith('chat-1', ['q2', 'sys1', 'q1'])
  })

  it('ignores a reorder that would run off either end of the visible stack, or names no card', () => {
    const { get } = renderActions({})
    act(() => { get().onReorder('q1', 'next') })
    act(() => { get().onReorder('q2', 'later') })
    act(() => { get().onReorder('nope', 'later') })
    expect(apiMocks.reorderQueuedMessages).not.toHaveBeenCalled()
  })

  it('makes no optimistic store change — the server broadcast is authoritative', () => {
    const { get, store } = renderActions({})
    act(() => { get().onReorder('q2', 'next') })
    expect(apiMocks.reorderQueuedMessages).toHaveBeenCalledWith('chat-1', ['q2', 'q1'])
    expect(queueIdsIn(store)).toEqual(['q1', 'q2'])
  })
})

describe('useQueuedMessageActions — in-flight latch (#5891 item 2)', () => {
  it('latches the card while an interrupt is in flight and holds it until the row is retired', async () => {
    // An accepted interrupt is not finished when its response lands: the entry is
    // dequeued and started, and the card only goes away with the queue_pop frame.
    // Releasing on the response would re-enable the button inside that gap, and
    // the next click would interrupt the turn the first click just promoted.
    const d = deferred()
    apiMocks.interruptSlot.mockReturnValue(d.promise)
    const rows = [queued('q1', 'run the tests'), queued('q2', 'then deploy')]
    const { get, setQueue } = renderActions({ rows })
    act(() => { get().onInterrupt('q2') })
    await waitFor(() => expect(get().pendingIds.has('q2')).toBe(true))

    await act(async () => { d.resolve({ ok: true }) })
    // Still latched: the response arrived, the card has not gone yet.
    expect(get().pendingIds.has('q2')).toBe(true)

    // The frame lands and the row disappears.
    await act(async () => { setQueue([rows[0]]) })
    await waitFor(() => expect(get().pendingIds.has('q2')).toBe(false))
  })

  it('releases an interrupt immediately on rejection so the user can retry', async () => {
    // Nothing was promoted and the card is the same card, so holding it would
    // strand a control over an entry that is still queued.
    const d = deferred()
    apiMocks.interruptSlot.mockReturnValue(d.promise)
    const { get } = renderActions({})
    act(() => { get().onInterrupt('q2') })
    await waitFor(() => expect(get().pendingIds.has('q2')).toBe(true))
    await act(async () => { d.reject(new Error('offline')); await d.promise.catch(() => undefined) })
    await waitFor(() => expect(get().pendingIds.has('q2')).toBe(false))
  })

  it('releases an interrupt the server declined to select, since that card stays queued', async () => {
    // A second "run now" while another stop owns the slot answers 200 without
    // promoting the card. No row retires, so a latch would never release.
    const d = deferred()
    apiMocks.interruptSlot.mockReturnValue(d.promise)
    const { get } = renderActions({})
    act(() => { get().onInterrupt('q2') })
    await waitFor(() => expect(get().pendingIds.has('q2')).toBe(true))
    await act(async () => { d.resolve({ ok: true, info: 'stop already in progress', queue_selected: false }) })
    await waitFor(() => expect(get().pendingIds.has('q2')).toBe(false))
  })

  it('latches cancel and edit only for their request, since their dispatch settles the card', async () => {
    const d = deferred()
    apiMocks.editQueuedMessage.mockReturnValue(d.promise)
    const { get } = renderActions({})
    act(() => { get().onEdit('q1', 'changed') })
    await waitFor(() => expect(get().pendingIds.has('q1')).toBe(true))
    await act(async () => { d.resolve({ ok: true }) })
    // No retirement to wait for: edit rewrote the card in place.
    await waitFor(() => expect(get().pendingIds.has('q1')).toBe(false))
  })

  it('latches each card independently', async () => {
    const first = deferred()
    const second = deferred()
    apiMocks.interruptSlot.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)
    const rows = [queued('q1', 'run the tests'), queued('q2', 'then deploy')]
    const { get, setQueue } = renderActions({ rows })
    act(() => { get().onInterrupt('q1') })
    act(() => { get().onInterrupt('q2') })
    await waitFor(() => expect(get().pendingIds.has('q1')).toBe(true))
    expect(get().pendingIds.has('q2')).toBe(true)
    await act(async () => { first.resolve({ ok: true }) })
    await act(async () => { setQueue([rows[1]]) })
    await waitFor(() => expect(get().pendingIds.has('q1')).toBe(false))
    // The other card stays latched — one settled request must not unlock the rest.
    expect(get().pendingIds.has('q2')).toBe(true)
  })

  it('leaves the reorder arrows unlatched — QueueStack does not gate them on pendingIds', () => {
    const d = deferred()
    apiMocks.reorderQueuedMessages.mockReturnValue(d.promise)
    const { get } = renderActions({})
    act(() => { get().onReorder('q2', 'next') })
    expect(get().pendingIds.size).toBe(0)
  })

  it('releases the latch after a StrictMode mount/unmount/remount of its effects', async () => {
    // A request can outlive its host, which invites a `mounted` ref around the
    // release. Under the StrictMode this app renders in, the obvious form of that
    // guard latches false on the simulated unmount and never recovers, leaving
    // every card's controls disabled for the rest of the session after one click.
    // This is the test that catches it. Cancel is the action used here because its
    // latch settles on the response alone, so a failure to release can only be the
    // guard rather than a row that has not been retired yet.
    const d = deferred()
    apiMocks.cancelQueuedMessage.mockReturnValue(d.promise)
    const rows = [queued('q1', 'run the tests')]
    const store = makeStore('chat-1', rows)
    let actions: QueuedMessageActions | null = null
    function Probe() {
      actions = useQueuedMessageActions({ slot: 'chat-1', allQueued: rows, visibleQueued: rows })
      return null
    }
    render(
      <StrictMode>
        <Provider store={store}><Probe /></Provider>
      </StrictMode>,
    )
    act(() => { actions!.onCancel('q1') })
    await waitFor(() => expect(actions!.pendingIds.has('q1')).toBe(true))
    await act(async () => { d.resolve({ ok: true }) })
    await waitFor(() => expect(actions!.pendingIds.has('q1')).toBe(false))
  })
})

describe('useQueuedMessageActions — no active slot', () => {
  it('does nothing without a slot', () => {
    const { get, store } = renderActions({ slot: null })
    act(() => {
      get().onCancel('q1')
      get().onCancelAll(['q1', 'q2'])
      get().onInterrupt('q1')
      get().onEdit('q1', 'changed')
      get().onReorder('q1', 'later')
    })
    for (const fn of Object.values(apiMocks)) expect(fn).not.toHaveBeenCalled()
    expect(queueIdsIn(store)).toEqual(['q1', 'q2'])
  })
})

describe('useQueuedMessageActions — callback identity', () => {
  it('keeps the four callbacks stable across a queue mutation so QueueStack does not repaint', async () => {
    const { get } = renderActions({})
    const before = get()
    act(() => { get().onEdit('q1', 'changed') })
    await waitFor(() => expect(apiMocks.editQueuedMessage).toHaveBeenCalled())
    const after = get()
    // The queue contents changed; the callbacks must not have. QueueStack is
    // memo-compared on these, and a fresh identity repaints the stack mid-animation.
    expect(after.onCancel).toBe(before.onCancel)
    expect(after.onCancelAll).toBe(before.onCancelAll)
    expect(after.onInterrupt).toBe(before.onInterrupt)
    expect(after.onEdit).toBe(before.onEdit)
    expect(after.onReorder).toBe(before.onReorder)
  })
})
