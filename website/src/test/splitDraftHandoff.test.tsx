/**
 * Split View's draft hand-off: the chat opened into split view shows its
 * unsent draft in its pane's composer, the pane's draft is the only copy
 * while split view is open, and leaving split view (or the page's next mount
 * after leaving it by reload or navigation) hands the pane's draft back.
 */
import { act, render } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { __resetPaneDraftsForTests, mergePaneDraft, readPaneDraft } from '../utils/chatPaneDrafts'
import { createComposerDraftStore } from '../chat-core/composer/draftStore'
import { useComposerDraftStores } from '../pages/chat/page/composerDrafts'
import { useSplitDraftHandoff } from '../pages/chat/page/splitDraftHandoff'
import { SPLIT_DRAFT_HANDOFF_KEY, followSplitDraftHandoff } from '../utils/splitDraftHandoffRecord'
import { useChatPaneDraft } from '../components/useChatPaneDraft'
import type { PasteBlock } from '../utils/pasteTokens'
import { PASTE_DRAFTS_KEY } from '../utils/chatPasteDrafts'

type PaneHandle = ReturnType<typeof useChatPaneDraft>

afterEach(() => {
  vi.restoreAllMocks()
  sessionStorage.removeItem(SPLIT_DRAFT_HANDOFF_KEY)
  localStorage.clear()
  __resetPaneDraftsForTests()
})

function Pane({ slot, onDraft }: { slot: string; onDraft: (d: PaneHandle) => void }) {
  onDraft(useChatPaneDraft(slot))
  return null
}

function renderPage(text: string, files: string[] = [], at: { slot: string; splitOn: boolean; ownsSplit?: boolean } = { slot: 'slot-a', splitOn: false }) {
  const composerDraft = createComposerDraftStore(text)
  const composerSlotRef = { current: at.slot as string | null }
  const stagedNowRef = { current: { files, pastes: [] as PasteBlock[] } }
  const out: { pane: PaneHandle | null; stores: ReturnType<typeof useComposerDraftStores> | null } = { pane: null, stores: null }
  function Page({ splitOn, pane = true }: { splitOn: boolean; pane?: boolean }) {
    const stores = useComposerDraftStores()
    out.stores = stores
    useSplitDraftHandoff({
      splitOn, ownsSplit: at.ownsSplit ?? true, composerSlotRef, composerDraft, stores, stagedNowRef,
      setPendingFiles: (next) => { stagedNowRef.current.files = typeof next === 'function' ? next(stagedNowRef.current.files) : next },
      setPasteBlocks: (next) => { stagedNowRef.current.pastes = next },
    })
    return splitOn && pane ? <Pane slot="slot-a" onDraft={(d) => { out.pane = d }} /> : null
  }
  const view = render(<Page splitOn={at.splitOn} />)
  const split = (on: boolean, pane?: boolean) => view.rerender(<Page splitOn={on} pane={pane} />)
  return { composerDraft, composerSlotRef, stagedNowRef, out, split, unmount: view.unmount }
}

describe('Split View draft hand-off', () => {
  it('moves the unsent draft and its files into the pane, and the page keeps its copy for a closed tab', () => {
    const page = renderPage('teh recieve', ['/workspace/project/a.txt'])
    page.split(true)
    expect(page.out.pane?.input).toBe('teh recieve')
    expect(page.out.pane?.pendingFiles).toEqual(['/workspace/project/a.txt'])
    expect(page.composerDraft.get()).toBe('teh recieve')
  })

  it('moves nothing when the hand-off cannot be recorded', () => {
    const setItem = Storage.prototype.setItem
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === SPLIT_DRAFT_HANDOFF_KEY) throw new DOMException('full', 'QuotaExceededError')
      setItem.call(this, key, value)
    })
    const page = renderPage('teh recieve')
    page.split(true)
    expect(page.out.pane?.input).toBe('')
    expect(page.composerDraft.get()).toBe('teh recieve')
  })

  it('hands the edited pane draft back to the page composer on leaving', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('the receive') })
    page.split(false)
    expect(page.composerDraft.get()).toBe('the receive')
  })

  it('keeps text that reached the page composer in split view, after the pane draft or in front of it', () => {
    for (const [arrived, back] of [['teh recieve\n\nprompt', 'the receive\n\nprompt'], ['/cmd\n\nteh recieve', '/cmd\n\nthe receive']]) {
      const page = renderPage('teh recieve')
      page.split(true)
      act(() => { page.out.pane?.setInput('the receive'); page.composerDraft.set(arrived) })
      page.split(false)
      expect(page.composerDraft.get()).toBe(back)
      page.unmount()
    }
  })

  it('leaves the tab\'s hand-off alone in a popout or an embedded page', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    renderPage('', [], { slot: 'slot-b', splitOn: false, ownsSplit: false })
    expect(sessionStorage.getItem(SPLIT_DRAFT_HANDOFF_KEY)).toBe('slot-a')
    page.split(false)
    renderPage('other', [], { slot: 'slot-b', splitOn: true, ownsSplit: false })
    expect([sessionStorage.getItem(SPLIT_DRAFT_HANDOFF_KEY), readPaneDraft('slot-b').text]).toEqual([null, ''])
  })

  it('does not double the pane draft when the stored copy took it on pagehide', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('teh recieve, edited') })
    page.composerSlotRef.current = 'slot-b'
    act(() => { window.dispatchEvent(new Event('pagehide')) })
    page.split(false)
    expect(page.out.stores?.drafts.current['slot-a']).toBe('teh recieve, edited')
  })

  it('leaves the page draft empty when the pane sent it', () => {
    const page = renderPage('teh recieve', ['/workspace/project/a.txt'])
    page.split(true)
    act(() => { page.out.pane?.setInput(''); page.out.pane?.setPendingFiles([]) })
    page.split(false)
    expect(page.composerDraft.get()).toBe('')
    expect(page.stagedNowRef.current.files).toEqual([])
  })

  it('keeps the pane edits in the page stored copy when the tab closes in split view', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('the receive') })
    act(() => { window.dispatchEvent(new Event('pagehide')) })
    page.unmount()
    // A new tab: sessionStorage, and with it the pane's copy and the record, is gone.
    sessionStorage.clear()
    __resetPaneDraftsForTests()
    const next = renderPage('')
    expect(next.out.stores?.drafts.current['slot-a']).toBe('the receive')
  })

  it('keeps the edits of a pane remounted in split view, which parks after the page, when the tab closes', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    page.split(true, false)
    page.split(true, true)
    act(() => { page.out.pane?.setInput('the receive') })
    act(() => { window.dispatchEvent(new Event('pagehide')) })
    expect(page.out.stores?.drafts.current['slot-a']).toBe('the receive')
  })

  it('does not keep a draft the pane sent when the tab closes in split view', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    page.out.stores!.drafts.current['slot-a'] = 'teh recieve'
    act(() => { page.out.pane?.setInput('') })
    act(() => { window.dispatchEvent(new Event('pagehide')) })
    expect(page.out.stores?.drafts.current['slot-a'] ?? '').toBe('')
  })

  it('does not let a failed hand-back overwrite later edits on the next mount', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('the receive') })
    const setItem = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (this === localStorage) throw new DOMException('full', 'QuotaExceededError')
      setItem.call(this, key, value)
    })
    page.split(false)
    expect(page.composerDraft.get()).toBe('the receive')
    refuse.mockRestore()
    page.out.stores!.drafts.current['slot-a'] = 'the receive, edited'
    page.out.stores!.saveDrafts()
    page.unmount()
    const next = renderPage('the receive, edited')
    expect(next.composerDraft.get()).toBe('the receive, edited')
    expect(sessionStorage.getItem(SPLIT_DRAFT_HANDOFF_KEY)).toBeNull()
  })

  it('hands the pane edits back on the next mount when the hand-back save was refused', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('the receive') })
    const setItem = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (this === localStorage) throw new DOMException('full', 'QuotaExceededError')
      setItem.call(this, key, value)
    })
    page.split(false)
    page.unmount()
    refuse.mockRestore()
    const next = renderPage('')
    expect(next.composerDraft.get()).toBe('the receive')
  })

  it('hands the pane paste back on the next mount when only the paste save was refused', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    const block = { id: 'p1', seq: 1, lines: 60, content: 'line 1\nline 60' }
    act(() => { page.out.pane?.setInput('the receive'); page.out.pane?.setPasteBlocks([block]) })
    const setItem = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === PASTE_DRAFTS_KEY) throw new DOMException('full', 'QuotaExceededError')
      setItem.call(this, key, value)
    })
    page.split(false)
    page.unmount()
    refuse.mockRestore()
    expect(renderPage('the receive').stagedNowRef.current.pastes).toEqual([block])
  })

  it('keeps a refused hand-back pending when split view opens on another chat', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('the receive') })
    const setItem = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (this === localStorage) throw new DOMException('full', 'QuotaExceededError')
      setItem.call(this, key, value)
    })
    page.split(false)
    page.composerSlotRef.current = 'slot-b'
    page.composerDraft.set('other')
    page.split(true, false)
    page.split(false, false)
    page.unmount()
    refuse.mockRestore()
    expect(renderPage('').composerDraft.get()).toBe('the receive')
  })

  it('keeps the hand-off when neither the hand-back save nor its pending record is stored', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('the receive') })
    const setItem = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (this === localStorage || key === 'mc-split-draft-handoff-pending') throw new DOMException('full', 'QuotaExceededError')
      setItem.call(this, key, value)
    })
    page.split(false)
    page.unmount()
    refuse.mockRestore()
    expect(renderPage('').composerDraft.get()).toBe('the receive')
  })

  it('hands a refused hand-back to the pane when the page next mounts in split view', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('the receive') })
    const setItem = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (this === localStorage) throw new DOMException('full', 'QuotaExceededError')
      setItem.call(this, key, value)
    })
    page.split(false)
    page.unmount()
    refuse.mockRestore()
    const next = renderPage('teh recieve', [], { slot: 'slot-a', splitOn: true })
    expect(next.out.pane?.input).toBe('the receive')
    next.split(false)
    expect(next.composerDraft.get()).toBe('the receive')
  })

  it('keeps a stale refused hand-back out of a pane that mounts in split view after a newer page edit', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('the receive') })
    const setItem = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (this === localStorage) throw new DOMException('full', 'QuotaExceededError')
      setItem.call(this, key, value)
    })
    page.split(false)
    refuse.mockRestore()
    page.out.stores!.drafts.current['slot-a'] = 'newer'
    page.out.stores!.saveDrafts()
    page.unmount()
    const next = renderPage('newer', [], { slot: 'slot-a', splitOn: true })
    expect(next.out.pane?.input).toBe('newer')
  })

  it('hands back a pending recovery on mount when storage refuses pending-record writes', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('the receive') })
    const setItem = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (this === localStorage) throw new DOMException('full', 'QuotaExceededError')
      setItem.call(this, key, value)
    })
    page.split(false)
    page.unmount()
    refuse.mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === 'mc-split-draft-handoff-pending') throw new DOMException('full', 'QuotaExceededError')
      setItem.call(this, key, value)
    })
    expect(renderPage('').composerDraft.get()).toBe('the receive')
  })

  it('keeps text that reached the page composer after a remount in split view', () => {
    const first = renderPage('teh recieve')
    first.split(true)
    act(() => { first.out.pane?.setInput('the receive') })
    first.unmount()
    const next = renderPage('the receive', [], { slot: 'slot-a', splitOn: true })
    act(() => { next.composerDraft.set('the receive\n\nprompt') })
    act(() => { window.dispatchEvent(new Event('pagehide')) })
    expect(readPaneDraft('slot-a').text).toBe('the receive\n\nprompt')
  })

  it('keeps text that reached the page composer in the copies a pagehide stores', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('the receive'); page.composerDraft.set('teh recieve\n\nprompt') })
    act(() => { window.dispatchEvent(new Event('pagehide')) })
    expect([readPaneDraft('slot-a').text, page.out.stores?.drafts.current['slot-a']]).toEqual(['the receive\n\nprompt', 'the receive\n\nprompt'])
  })

  it('keeps the pane edits in the page stored copy when the page unmounts in split view', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('the receive') })
    page.unmount()
    sessionStorage.clear()
    __resetPaneDraftsForTests()
    const next = renderPage('')
    expect(next.out.stores?.drafts.current['slot-a']).toBe('the receive')
  })

  it('writes the stored draft when the page has moved to another chat', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('the receive') })
    page.composerSlotRef.current = 'slot-b'
    page.split(false)
    expect(page.out.stores?.drafts.current['slot-a']).toBe('the receive')
  })

  it('hands the draft back from the replacement after the pane switched its memory mode', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    // The pane switch: its draft is re-parked under the replacement, which the page now shows.
    act(() => { page.out.pane?.setInput('') })
    mergePaneDraft('slot-b', 'teh recieve', [])
    followSplitDraftHandoff('slot-a', 'slot-b')
    page.composerSlotRef.current = 'slot-b'
    page.split(false)
    expect(page.composerDraft.get()).toBe('teh recieve')
  })

  it('hands the draft back from the replacement when storage refuses the followed record', () => {
    const page = renderPage('teh recieve')
    page.split(true)
    act(() => { page.out.pane?.setInput('') })
    mergePaneDraft('slot-b', 'teh recieve', [])
    const setItem = Storage.prototype.setItem
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === SPLIT_DRAFT_HANDOFF_KEY) throw new DOMException('full', 'QuotaExceededError')
      setItem.call(this, key, value)
    })
    followSplitDraftHandoff('slot-a', 'slot-b')
    page.composerSlotRef.current = 'slot-b'
    page.split(false)
    expect(page.composerDraft.get()).toBe('teh recieve')
  })

  it('keeps the earlier hand-off when the page remounts in split view on another chat with a draft', () => {
    const first = renderPage('teh recieve')
    first.split(true)
    first.unmount()
    const next = renderPage('other', [], { slot: 'slot-b', splitOn: true })
    next.split(false)
    expect(next.out.stores?.drafts.current['slot-a']).toBe('teh recieve')
  })

  it('does not bring a draft sent in split view back after a remount', () => {
    const first = renderPage('teh recieve')
    first.split(true)
    act(() => { first.out.pane?.setInput('') })
    first.unmount()
    const next = renderPage('')
    expect(next.composerDraft.get()).toBe('')
    next.split(true)
    expect(next.out.pane?.input).toBe('')
  })

  it('hands an edited draft back once after a remount, and splits again without doubling it', () => {
    const first = renderPage('teh recieve')
    first.split(true)
    act(() => { first.out.pane?.setInput('the receive') })
    first.unmount()
    const next = renderPage('')
    expect(next.composerDraft.get()).toBe('the receive')
    next.split(true)
    expect(next.out.pane?.input).toBe('the receive')
  })
})
