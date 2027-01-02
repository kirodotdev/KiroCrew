import { describe, it, expect, beforeEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { useChatPaneDraft } from './useChatPaneDraft'
import { useMessageQuote } from '../chat-core/composer/useMessageQuote'
import { PANE_DRAFTS_KEY, mergePaneDraft, readPaneDraft, type PaneDraftHost, __resetPaneDraftsForTests } from '../utils/chatPaneDrafts'

/* A reload (an update's gateway restart reloads the tab) never unmounts the
 * pane, so the unmount park does not run. The unsent text must still come
 * back in the same chat after the reload. */
describe('useChatPaneDraft across a page reload', () => {
  beforeEach(() => {
    sessionStorage.clear()
    __resetPaneDraftsForTests()
  })

  it('restores the unsent composer text after the page reloads', () => {
    const { result } = renderHook(() => useChatPaneDraft('member-a'))
    act(() => { result.current.setInput('a long unsent draft') })
    act(() => { window.dispatchEvent(new Event('pagehide')) })
    // The reload: this tab's in-memory state is gone, sessionStorage stays.
    const kept = sessionStorage.getItem(PANE_DRAFTS_KEY)
    __resetPaneDraftsForTests()
    if (kept !== null) sessionStorage.setItem(PANE_DRAFTS_KEY, kept)
    const reloaded = renderHook(() => useChatPaneDraft('member-a'))
    expect(reloaded.result.current.input).toBe('a long unsent draft')
  })

  it('restores a quoted message with its own chat, after a reload too, and not once it was sent', () => {
    const pane = (slot: string) => renderHook(({ slot }) => {
      const draft = useChatPaneDraft(slot)
      return { draft, quote: useMessageQuote({ slot, parked: draft.quoteRef }) }
    }, { initialProps: { slot } })
    const first = pane('member-a')
    act(() => first.result.current.quote.quoteMessage('assistant', 'the reply', 't1', 'm1'))
    act(() => { window.dispatchEvent(new Event('pagehide')) })
    const kept = sessionStorage.getItem(PANE_DRAFTS_KEY)
    __resetPaneDraftsForTests()
    sessionStorage.setItem(PANE_DRAFTS_KEY, kept!)
    const { result, rerender, unmount } = pane('member-a')
    expect(result.current.quote.pendingQuote).toEqual({ role: 'assistant', text: 'the reply', ts: 't1', mid: 'm1' })
    rerender({ slot: 'member-b' })
    expect(result.current.quote.pendingQuote).toBeNull()
    rerender({ slot: 'member-a' })
    expect(result.current.quote.pendingQuote?.text).toBe('the reply')
    rerender({ slot: 'member-b' })
    // A command that ran, then text that arrived, while the chat was left: neither takes the quote.
    act(() => { mergePaneDraft('member-a', '/late-command', []); result.current.draft.dropParked('member-a', '/late-command'); mergePaneDraft('member-a', 'a late arrival', []) })
    rerender({ slot: 'member-a' })
    expect(result.current.quote.pendingQuote?.text).toBe('the reply')
    expect(result.current.draft.input).toBe('a late arrival')
    act(() => { result.current.quote.consume('') })
    unmount()
    expect(pane('member-a').result.current.quote.pendingQuote).toBeNull()
  })

  it.each([
    ['lent no draft', false, 'typed'],
    ['lent its draft, which takes the text back', true, ''],
  ])('a Split View pane keeps its quote for its next visit when the page %s', (_what, lends, parkedText) => {
    let page = ''
    const host: PaneDraftHost = {
      lend: () => (lends ? { text: page, files: [], pastes: [] } : null),
      keep: (_slot, draft) => { page = draft.text; return { shown: null, stored: true } },
      drop: () => false, ownsPark: () => null, restore: () => false,
    }
    const pane = () => renderHook(() => {
      const draft = useChatPaneDraft('chat-1', host)
      return { draft, quote: useMessageQuote({ slot: 'chat-1', parked: draft.quoteRef }) }
    })
    const first = pane()
    act(() => { first.result.current.draft.setInput('typed'); first.result.current.quote.quoteMessage('assistant', 'the reply') })
    first.unmount()
    expect(readPaneDraft('chat-1')).toEqual({ text: parkedText, files: [], pastes: [], quote: { role: 'assistant', text: 'the reply' } })
    const again = pane()
    expect(again.result.current.draft.input).toBe('typed')
    expect(again.result.current.quote.pendingQuote?.text).toBe('the reply')
    act(() => { again.result.current.quote.clearQuote() })
    again.unmount()
    expect(readPaneDraft('chat-1').quote).toBeUndefined()
  })

  it('a page restored from the back/forward cache keeps one copy of the text', () => {
    const { result } = renderHook(() => useChatPaneDraft('member-a'))
    act(() => { result.current.setInput('draft') })
    act(() => { window.dispatchEvent(new Event('pagehide')) })
    // The test environment's PageTransitionEvent ignores `persisted`, so set it.
    const restored = Object.defineProperty(new Event('pageshow'), 'persisted', { value: true })
    act(() => { window.dispatchEvent(restored) })
    // The live composer holds the text; the store holds no second copy that a
    // later arrival would merge back in on top of it.
    expect(result.current.input).toBe('draft')
    expect(readPaneDraft('member-a').text).toBe('')
  })
})
