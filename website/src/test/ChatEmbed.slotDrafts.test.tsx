/**
 * ChatEmbed keeps its unsent draft and paste blocks in the full chat's per-slot
 * stores (`chatDrafts`, `chatPasteDrafts`), so a paste chip survives the app
 * swapping the embed for `ChatPanel` on the same slot, or mounting the embed
 * again.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import React from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { resetEmbedRecoveryForTests, stashEmbedRecovery } from '../app-sdk/embedSendRecovery'
import { __resetForTests as resetDrafts, DRAFTS_KEY, loadDrafts, saveDrafts, setDraft } from '../utils/chatDrafts'
import { keepInComposer } from '../utils/composerRestore'
import { __resetForTests as resetPasteDrafts, loadPasteDrafts, savePasteDrafts, setPasteDraft } from '../utils/chatPasteDrafts'

const mockGet = vi.fn()
const mockPost = vi.fn()

vi.mock('../app-sdk/index', () => ({
  useAppApi: () => ({ get: mockGet, post: mockPost }),
  useAppInfo: () => ({ name: 'test-app', version: '0', permissions: { api: ['/api/chat'], events: [] } }),
}))
vi.mock('../app-sdk/ChatMessageList', () => ({
  default: React.forwardRef(function MockList(_props: unknown, ref: React.Ref<unknown>) {
    React.useImperativeHandle(ref, () => ({ scrollToBottom: () => {} }), [])
    return <div data-testid="chat-message-list" />
  }),
}))

import ChatEmbed from '../app-sdk/ChatEmbed'

// Over both collapse thresholds.
const BIG = `${'x'.repeat(250)}\nsecond\nthird\nfourth`
const TOKEN = /^\[ Paste #1(?:\u2063[\u200b\u200c]+\u2063)? · 4 lines \]$/

let queryClient: QueryClient
const editor = () => screen.getByLabelText('Chat message') as HTMLTextAreaElement
const chip = () => document.querySelector('[data-paste-seq="1"]')

function embed(slotKey: string) {
  return <QueryClientProvider client={queryClient}><ChatEmbed slotKey={slotKey} /></QueryClientProvider>
}

async function mount(slotKey = 'slot-1') {
  let view!: ReturnType<typeof render>
  await act(async () => { view = render(embed(slotKey)) })
  return view
}

async function paste(text: string) {
  await act(async () => {
    fireEvent.paste(editor(), { clipboardData: { types: ['text/plain'], items: [], files: [], getData: () => text } })
  })
}

async function type(value: string) {
  await act(async () => { fireEvent.change(editor(), { target: { value } }) })
}

/** Another writer acts a moment after the embed's last save. */
const later = () => { vi.setSystemTime(Date.now() + 1) }

/** The full chat saving its whole map, read earlier, while it edits another slot. */
function saveStaleMap(map: Record<string, string>) {
  later()
  setDraft(map, 'other', 'its own slot')
  saveDrafts(map)
}

/** A stale tab writes both its old drafts map and its old stamps map. */
function saveStaleMapAndStamps(map: Record<string, string>, stamps: string | null) {
  if (stamps) localStorage.setItem(`${DRAFTS_KEY}-ts`, stamps)
  saveStaleMap(map)
}

/** What the full chat would load for `slot` on mount. */
function stored(slot: string) {
  return { text: loadDrafts()[slot], blocks: loadPasteDrafts()[slot] }
}

function FullChatDraft({ slot, text }: { slot: string; text: string }) {
  React.useEffect(() => () => {
    const drafts = loadDrafts()
    setDraft(drafts, slot, text)
    saveDrafts(drafts)
  }, [slot, text])
  return <div>full chat</div>
}

beforeEach(() => {
  vi.clearAllMocks()
  resetEmbedRecoveryForTests()
  localStorage.clear()
  resetDrafts()
  resetPasteDrafts()
  vi.useFakeTimers()
  vi.spyOn(console, 'warn').mockImplementation(() => {})
  Element.prototype.scrollIntoView = vi.fn()
  mockGet.mockResolvedValue({ messages: [], running: false, title: '' })
  mockPost.mockResolvedValue({ ok: true, dispatched: true })
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('ChatEmbed per-slot drafts', () => {
  it('a paste chip is stored as the full chat stores it, text and block together', async () => {
    await mount()
    await paste(BIG)
    const { text, blocks } = stored('slot-1')
    expect(text).toBe(editor().value)
    expect(text).toMatch(TOKEN)
    expect(blocks).toEqual([expect.objectContaining({ seq: 1, lines: 4, content: BIG })])
  })

  it('an embed mounted again for the slot shows the chip, and sends the pasted text', async () => {
    const first = await mount()
    await paste(BIG)
    const token = editor().value
    first.unmount()
    await mount()
    expect(editor().value).toBe(token)
    expect(chip()).not.toBeNull()
    await act(async () => { fireEvent.click(screen.getByLabelText('Send message')) })
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect((mockPost.mock.calls[0][1] as { message: string }).message).toBe(BIG)
  })

  it('seeds from a draft the full chat stored for the slot', async () => {
    const block = { id: 'p1', seq: 1, lines: 4, content: BIG }
    const token = '[ Paste #1 · 4 lines ]'
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-1', `see ${token}`)
    saveDrafts(drafts)
    const pastes = loadPasteDrafts()
    setPasteDraft(pastes, 'slot-1', [block])
    savePasteDrafts(pastes)
    await mount()
    expect(editor().value).toBe(`see ${token}`)
    expect(chip()).not.toBeNull()
  })

  it('text typed just before the editor loses focus is stored at once', async () => {
    await mount()
    await paste(BIG)
    const token = editor().value
    await type(`${token} and more`)
    // Inside the typing debounce: the stored text is still the paste's.
    expect(stored('slot-1').text).toBe(token)
    await act(async () => { fireEvent.blur(editor()) })
    expect(stored('slot-1').text).toBe(`${token} and more`)
  })

  it('text typed just before the embed unmounts is stored', async () => {
    const view = await mount()
    await type('half a thought')
    expect(stored('slot-1').text).toBeUndefined()
    view.unmount()
    expect(stored('slot-1').text).toBe('half a thought')
  })

  it('text typed just before the page unloads is stored', async () => {
    await mount()
    await type('closing the tab')
    expect(stored('slot-1').text).toBeUndefined()
    await act(async () => { window.dispatchEvent(new Event('beforeunload')) })
    expect(stored('slot-1').text).toBe('closing the tab')
  })

  it('a send clears the slot from both stores and leaves other slots as stored', async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'other', 'keep me')
    saveDrafts(drafts)
    await mount()
    await paste(BIG)
    expect(stored('slot-1').blocks).toHaveLength(1)
    await act(async () => { fireEvent.click(screen.getByLabelText('Send message')) })
    expect(stored('slot-1')).toEqual({ text: undefined, blocks: undefined })
    expect(loadDrafts().other).toBe('keep me')
  })

  it('a send of typed text clears the stored text at once, not after the typing debounce', async () => {
    await mount()
    await type('plain words')
    await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    expect(stored('slot-1').text).toBe('plain words')
    await act(async () => { fireEvent.click(screen.getByLabelText('Send message')) })
    expect(stored('slot-1').text).toBeUndefined()
  })

  it('a full-chat write in the mount millisecond survives a one-update swap', async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-1', 'typed in the')
    saveDrafts(drafts)
    later()
    let view!: ReturnType<typeof render>
    await act(async () => {
      view = render(
        <QueryClientProvider client={queryClient}>
          <FullChatDraft slot="slot-1" text="typed in the full chat" />
        </QueryClientProvider>,
      )
    })
    await act(async () => { view.rerender(embed('slot-1')) })
    expect(stored('slot-1').text).toBe('typed in the full chat')
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('typed in the full chat')
  })

  it('a genuine write in the re-prop millisecond is taken in', async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-2', 'typed in the')
    saveDrafts(drafts)
    const view = await mount('slot-1')
    later()
    await act(async () => { view.rerender(embed('slot-2')) })
    const next = loadDrafts()
    setDraft(next, 'slot-2', 'typed in the full chat')
    saveDrafts(next)
    await act(async () => { fireEvent.focus(editor()) })
    expect(stored('slot-2').text).toBe('typed in the full chat')
    expect(editor().value).toBe('typed in the full chat')
  })

  it('an embed mounted on an emptied slot rejects an older whole-map write-back', async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-1', 'already sent')
    saveDrafts(drafts)
    const stale = loadDrafts()
    const staleStamps = localStorage.getItem(`${DRAFTS_KEY}-ts`)
    later()
    const cleared = loadDrafts()
    setDraft(cleared, 'slot-1', '')
    saveDrafts(cleared)
    await mount()
    saveStaleMapAndStamps(stale, staleStamps)
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('')
    expect(stored('slot-1').text).toBeUndefined()
  })

  it('a stale whole-map write-back after send does not restore the sent draft', async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-1', 'send this once')
    saveDrafts(drafts)
    const stale = loadDrafts()
    const staleStamps = localStorage.getItem(`${DRAFTS_KEY}-ts`)
    await mount()
    await act(async () => { fireEvent.click(screen.getByLabelText('Send message')) })
    expect(stored('slot-1').text).toBeUndefined()
    if (staleStamps) localStorage.setItem(`${DRAFTS_KEY}-ts`, staleStamps)
    saveStaleMap(stale)
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('')
    expect(stored('slot-1').text).toBeUndefined()
  })

  it('a same-tab whole-map write-back after send, with no stamp, does not restore the sent draft', async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-1', 'send this once')
    saveDrafts(drafts)
    const stale = loadDrafts()
    await mount()
    later()
    await act(async () => { fireEvent.click(screen.getByLabelText('Send message')) })
    expect(stored('slot-1').text).toBeUndefined()
    saveStaleMap(stale)
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('')
    expect(stored('slot-1').text).toBeUndefined()
  })

  it('an embed mounted again after a same-tab write-back of a sent draft starts empty', async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-1', 'send this once')
    saveDrafts(drafts)
    const stale = loadDrafts()
    const first = await mount()
    later()
    await act(async () => { fireEvent.click(screen.getByLabelText('Send message')) })
    saveStaleMap(stale)
    first.unmount()
    await mount()
    expect(editor().value).toBe('')
  })

  it('a same-tab write-back holding an earlier text of the sent draft does not restore it', async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-1', 'send th')
    saveDrafts(drafts)
    const stale = loadDrafts()
    await mount()
    later()
    await type('send this once')
    await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    later()
    await act(async () => { fireEvent.click(screen.getByLabelText('Send message')) })
    saveStaleMap(stale)
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('')
    expect(stored('slot-1').text).toBeUndefined()
  })

  it('a send after another writer emptied the slot still rejects stale write-back', async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-1', 'send this once')
    saveDrafts(drafts)
    const stale = loadDrafts()
    const staleStamps = localStorage.getItem(`${DRAFTS_KEY}-ts`)
    await mount()
    later()
    const cleared = loadDrafts()
    setDraft(cleared, 'slot-1', '')
    saveDrafts(cleared)
    await act(async () => { fireEvent.click(screen.getByLabelText('Send message')) })
    expect(stored('slot-1').text).toBeUndefined()
    saveStaleMapAndStamps(stale, staleStamps)
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('')
    expect(stored('slot-1').text).toBeUndefined()
  })

  it('a send in the millisecond of another edit rejects a stale write-back with that stamp', async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-1', 'send this once')
    saveDrafts(drafts)
    const stale = loadDrafts()
    await mount()
    later()
    const edit = loadDrafts()
    setDraft(edit, 'slot-1', 'unrelated edit')
    saveDrafts(edit)
    const staleStamps = localStorage.getItem(`${DRAFTS_KEY}-ts`)
    await act(async () => { fireEvent.click(screen.getByLabelText('Send message')) })
    expect(stored('slot-1').text).toBeUndefined()
    saveStaleMapAndStamps(stale, staleStamps)
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).not.toBe('send this once')
  })

  it('a genuine write in the send millisecond is taken in', async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-1', 'send me')
    saveDrafts(drafts)
    await mount()
    later()
    await act(async () => { fireEvent.click(screen.getByLabelText('Send message')) })
    expect(stored('slot-1').text).toBeUndefined()
    const next = loadDrafts()
    setDraft(next, 'slot-1', 'answer handed back')
    saveDrafts(next)
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('answer handed back')
  })

  it('a genuine write in the millisecond the embed sees the slot emptied is kept', async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-1', 'embed draft')
    saveDrafts(drafts)
    await mount()
    later()
    const cleared = loadDrafts()
    setDraft(cleared, 'slot-1', '')
    saveDrafts(cleared)
    later()
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('embed draft')
    const next = loadDrafts()
    setDraft(next, 'slot-1', 'answer')
    saveDrafts(next)
    await act(async () => { fireEvent.focus(editor()) })
    expect(stored('slot-1').text ?? '').toContain('answer')
  })

  it("a re-prop to another slot keeps each slot's own draft", async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-2', 'second slot text')
    saveDrafts(drafts)
    const view = await mount('slot-1')
    await paste(BIG)
    const token = editor().value
    await act(async () => { view.rerender(embed('slot-2')) })
    expect(editor().value).toBe('second slot text')
    expect(chip()).toBeNull()
    expect(stored('slot-1').text).toBe(token)
    await act(async () => { view.rerender(embed('slot-1')) })
    expect(editor().value).toBe(token)
    expect(chip()).not.toBeNull()
    expect(stored('slot-2').text).toBe('second slot text')
  })

  it('text typed just before a re-prop is stored for the slot it was typed in', async () => {
    const view = await mount('slot-1')
    await type('typed as it switched')
    await act(async () => { view.rerender(embed('slot-2')) })
    expect(editor().value).toBe('')
    expect(stored('slot-1').text).toBe('typed as it switched')
    expect(stored('slot-2').text).toBeUndefined()
  })

  it("a recovery parked for the next slot lands on that slot's draft on a re-prop", async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-2', 'second slot text')
    saveDrafts(drafts)
    stashEmbedRecovery({ app: 'test-app', slot: 'slot-2' }, { tail: { role: 'error', content: 'Not sent', sendId: 's-1' }, restoreText: 'handed back' })
    const view = await mount('slot-1')
    await type('first slot text')
    await act(async () => { view.rerender(embed('slot-2')) })
    expect(editor().value).toBe('second slot text\n\nhanded back')
    expect(stored('slot-1').text).toBe('first slot text')
    await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    expect(stored('slot-2').text).toBe('second slot text\n\nhanded back')
  })

  it('text another writer stored while the embed is mounted is taken in on focus', async () => {
    await mount()
    await type('mine')
    await act(async () => { fireEvent.blur(editor()) })
    later()
    expect(keepInComposer('slot-1', 'handed back')).toBe('kept')
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('mine\n\nhanded back')
  })

  it('a save merges text another writer stored, so neither is lost', async () => {
    await mount()
    await paste(BIG)
    const token = editor().value
    later()
    expect(keepInComposer('slot-1', 'handed back')).toBe('kept')
    await type(`${token} more`)
    await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    const { text, blocks } = stored('slot-1')
    expect(text).toContain('handed back')
    expect(text).toContain(`${token} more`)
    expect(blocks).toEqual([expect.objectContaining({ content: BIG })])
    expect(editor().value).toBe(text)
    expect(chip()).not.toBeNull()
  })

  it('a cancelled unload adopts recovered text before the next edit', async () => {
    await mount()
    await type('mine')
    await act(async () => { fireEvent.blur(editor()) })
    await act(async () => { fireEvent.focus(editor()) })
    await type('mine more')
    later()
    expect(keepInComposer('slot-1', 'handed back')).toBe('kept')
    await act(async () => { window.dispatchEvent(new Event('beforeunload')) })
    expect(editor().value).toBe('mine more\n\nhanded back')
    await type('mine more\n\nhanded back and kept')
    await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    expect(editor().value).toBe('mine more\n\nhanded back and kept')
    expect(stored('slot-1').text).toBe('mine more\n\nhanded back and kept')
  })

  it('a recovery after trailing newline whitespace is kept once with a concurrent edit', async () => {
    await mount()
    await type('mine\n  ')
    await act(async () => { fireEvent.blur(editor()) })
    await act(async () => { fireEvent.focus(editor()) })
    await type('mine\n  more')
    later()
    expect(keepInComposer('slot-1', 'note')).toBe('kept')
    await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    expect(editor().value).toBe('mine\n  more\n\nnote')
    expect(stored('slot-1').text).toBe('mine\n  more\n\nnote')
  })

  it('a stale write-back of an older draft does not replace the composer', async () => {
    await mount()
    await type('first')
    await act(async () => { fireEvent.blur(editor()) })
    const stale = loadDrafts()
    await type('second')
    await act(async () => { fireEvent.blur(editor()) })
    saveStaleMap(stale)
    expect(stored('slot-1').text).toBe('first')
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('second')
    expect(stored('slot-1').text).toBe('second')
  })

  it('an entry emptied by another writer does not empty the composer', async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-1', 'keep this')
    saveDrafts(drafts)
    await mount()
    localStorage.removeItem('mc-chat-drafts')
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('keep this')
    // A send from the full chat empties the entry; writing it back would offer the sent text again.
    expect(stored('slot-1').text).toBeUndefined()
  })

  it('observing an emptied entry keeps an older whole-map write-back out', async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-1', 'embed draft')
    saveDrafts(drafts)
    await mount()
    later()
    const edited = loadDrafts()
    setDraft(edited, 'slot-1', 'full chat draft')
    saveDrafts(edited)
    const stale = loadDrafts()
    const staleStamps = localStorage.getItem(`${DRAFTS_KEY}-ts`)
    later()
    const cleared = loadDrafts()
    setDraft(cleared, 'slot-1', '')
    saveDrafts(cleared)
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('embed draft')
    saveStaleMapAndStamps(stale, staleStamps)
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('embed draft')
    expect(stored('slot-1').text).toBe('embed draft')
  })

  it('a stale copy the embed never saw does not replace the composer', async () => {
    await mount()
    await type('first draft and more')
    await act(async () => { fireEvent.blur(editor()) })
    later()
    // Another tab's full chat writes back its whole map, its stamps merged newest-first.
    localStorage.setItem('mc-chat-drafts', JSON.stringify({ ...JSON.parse(localStorage.getItem('mc-chat-drafts') ?? '{}'), 'slot-1': 'first dra' }))
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('first draft and more')
    expect(stored('slot-1').text).toBe('first draft and more')
  })

  it('an edit the full chat made to the draft is taken in by a composer left as it was', async () => {
    await mount()
    await type('mine and more')
    await act(async () => { fireEvent.blur(editor()) })
    later()
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-1', 'mine')
    saveDrafts(drafts)
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('mine')
    expect(stored('slot-1').text).toBe('mine')
  })

  it('two embeds on one slot settle on one merged draft instead of growing', async () => {
    await act(async () => { render(<>{embed('slot-1')}{embed('slot-1')}</>) })
    const [a, b] = screen.getAllByLabelText('Chat message') as HTMLTextAreaElement[]
    const step = async (fire: () => void) => { later(); await act(async () => { fire() }) }
    await step(() => fireEvent.change(a, { target: { value: 'aaa' } }))
    await step(() => fireEvent.blur(a))
    await step(() => fireEvent.change(b, { target: { value: 'bbb' } }))
    await step(() => fireEvent.blur(b))
    for (let i = 0; i < 4; i++) {
      await step(() => fireEvent.focus(a))
      await step(() => fireEvent.focus(b))
    }
    expect(a.value).toBe('bbb\n\naaa')
    expect(b.value).toBe('bbb\n\naaa')
    expect(stored('slot-1').text).toBe('bbb\n\naaa')
  })

  it('the full chat saving after the embed mounted is taken in, not doubled', async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-1', 'typed in the')
    saveDrafts(drafts)
    await mount()
    later()
    const next = loadDrafts()
    setDraft(next, 'slot-1', 'typed in the full chat')
    saveDrafts(next)
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('typed in the full chat')
  })

  it.each([
    ['typed on', 'mine more', 'mine more\n\nnote'],
    ['deleted down', 'mi', 'mi\n\nnote'],
  ])('text handed back while the editor keeps focus is added once to text %s', async (_, typed, want) => {
    await mount()
    await type('mine')
    await act(async () => { fireEvent.blur(editor()) })
    await act(async () => { fireEvent.focus(editor()) })
    await type(typed)
    later()
    expect(keepInComposer('slot-1', 'note')).toBe('kept')
    expect(stored('slot-1').text).toBe('mine\n\nnote')
    await act(async () => { await vi.advanceTimersByTimeAsync(400) })
    expect(editor().value).toBe(want)
    expect(stored('slot-1').text).toBe(want)
  })

  it('a stale write-back of a draft saved many saves ago does not replace the composer', async () => {
    await mount()
    await type('draft 0')
    await act(async () => { fireEvent.blur(editor()) })
    const stale = loadDrafts()
    for (let i = 1; i <= 40; i++) {
      later()
      await type(`draft ${i}`)
      await act(async () => { fireEvent.blur(editor()) })
    }
    saveStaleMap(stale)
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('draft 40')
    expect(stored('slot-1').text).toBe('draft 40')
  })

  it('a re-prop to an emptied slot rejects an older whole-map write-back', async () => {
    const drafts = loadDrafts()
    setDraft(drafts, 'slot-2', 'already sent')
    saveDrafts(drafts)
    const stale = loadDrafts()
    const staleStamps = localStorage.getItem(`${DRAFTS_KEY}-ts`)
    later()
    const cleared = loadDrafts()
    setDraft(cleared, 'slot-2', '')
    saveDrafts(cleared)
    const view = await mount('slot-1')
    await act(async () => { view.rerender(embed('slot-2')) })
    expect(editor().value).toBe('')
    saveStaleMapAndStamps(stale, staleStamps)
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('')
    expect(stored('slot-2').text).toBeUndefined()
  })

  it('a stale write-back after a re-prop away and back does not replace the composer', async () => {
    const view = await mount('slot-1')
    await type('old')
    await act(async () => { fireEvent.blur(editor()) })
    const stale = loadDrafts()
    later()
    await type('new')
    await act(async () => { fireEvent.blur(editor()) })
    await act(async () => { view.rerender(embed('slot-2')) })
    await act(async () => { view.rerender(embed('slot-1')) })
    saveStaleMap(stale)
    await act(async () => { fireEvent.focus(editor()) })
    expect(editor().value).toBe('new')
    expect(stored('slot-1').text).toBe('new')
  })
})
