/**
 * A finished reply in a Bot's chat offers Copy link, Pin and Mark unread in
 * its More menu, like a reply in a Sessions chat (#63176). The crewmate
 * `assistant` entry hands the host's `rowActions` to the shared bubble. Quote
 * is offered as in the Bot's chat, which puts these entries in More.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, cleanup, fireEvent, act } from '@testing-library/react'
import type { ChatMessage } from '../types'
import { mergeRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import { createTranscriptRenderers, type CrewmateRowActions } from '../pages/chat/transcriptRenderers'
import { PinNotices, pinNoticeText } from '../pages/chat/pinNotices'
import { i18nT } from '../i18n/t'
import { PinnedMessagesPanel } from '../pages/chat/PinnedMessagesPanel'
import { useCrewmateMessageJump } from '../components/ChatPaneTranscript'
import { hasMessageJumpFor, requestMessageJump } from '../lib/pendingMessageJump'
import { loadScrollAnchor, saveScrollAnchor } from '../hooks/virtualizer/ScrollAnchorCache'
import { renderHookWithProviders } from './helpers'

vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))
vi.mock('../hooks/useSmoothStream', () => ({ useSmoothStream: (content: string) => content }))

afterEach(() => cleanup())

const REPLY = {
  role: 'assistant',
  content: 'Start with the two open reviews.',
  cls: '',
  ts: '2026-12-30T18:01:00+00:00',
  meta: { mid: 'm-1' },
} as unknown as ChatMessage

const ctx = (messages: ChatMessage[]): MessageRenderContext => ({
  index: 0,
  messages,
  running: false,
  key: 'k0',
  hideCardOwnedOAuth: false,
  autoDeniedIds: new Set<string>(),
  wrapper: (children) => children,
  row: (children) => children,
  onQuoteMessage: () => {},
})

function draw(msg: ChatMessage, rowActions?: CrewmateRowActions) {
  const opts = { slot: 'member-radar', crewmate: { name: 'Radar' }, crewmateTranscript: () => [msg], rowActions }
  const entry = resolveRenderer(msg, mergeRenderers(createTranscriptRenderers(opts)))
  render(<>{entry!.render(msg, ctx([msg]))}</>)
}

const actions = (over: Partial<CrewmateRowActions> = {}): CrewmateRowActions => ({
  slot: 'member-radar',
  isPinned: () => false,
  onTogglePin: vi.fn(),
  onToggleUnread: vi.fn(),
  ...over,
})

const openMore = () =>
  fireEvent.pointerDown(screen.getByTestId('assistant-more-actions'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
const item = (name: string) => screen.queryByRole('menuitem', { name: new RegExp(`^${name}`) })

describe("a finished reply in a Bot's chat", () => {
  it('offers Copy link, Pin and Mark unread, and each acts on that reply', () => {
    const ra = actions()
    draw(REPLY, ra)
    openMore()
    expect(item('Copy link to message')).not.toBeNull()
    fireEvent.click(item('Pin message')!)
    expect(ra.onTogglePin).toHaveBeenCalledWith('m-1', REPLY.ts, 'assistant', REPLY.content)
    openMore()
    fireEvent.click(item('Mark unread from here')!)
    expect(ra.onToggleUnread).toHaveBeenCalledWith(REPLY.ts, 'm-1')
  })

  it('reads Unpin and Mark as read when it is the pinned and marked reply', () => {
    draw(REPLY, actions({ isPinned: (mid) => mid === 'm-1', markedReply: { ts: REPLY.ts!, mid: 'm-1' } }))
    openMore()
    expect(item('Unpin message')).not.toBeNull()
    expect(item('Pin message')).toBeNull()
    expect(item('Mark unread from here')).toBeNull()
  })
})

describe("a pin that fails in a Bot's chat", () => {
  it("is reported through the Sessions chat's own pin notices", () => {
    const onDismiss = vi.fn()
    const { rerender } = render(<PinNotices {...pinNoticeText('pin')} onDismiss={onDismiss} />)
    expect(screen.getByTestId('pin-error')).toHaveTextContent(i18nT('pages.chat.pins.pin_failed'))
    rerender(<PinNotices {...pinNoticeText('pin_limit')} onDismiss={onDismiss} />)
    expect(screen.getByRole('status')).toHaveTextContent(i18nT('pages.chat.pins.pin_limit_reached'))
    fireEvent.click(screen.getByRole('button', { name: i18nT('app.dismiss') }))
    expect(onDismiss).toHaveBeenCalled()
    rerender(<PinNotices {...pinNoticeText(null)} onDismiss={onDismiss} />)
    expect(screen.queryByRole('status')).toBeNull()
    expect(screen.queryByTestId('pin-error')).toBeNull()
  })

  it("backs the failure in a Bot's chat, where it floats over the rows", () => {
    const { rerender } = render(<PinNotices opaque {...pinNoticeText('pin')} onDismiss={() => {}} />)
    expect(screen.getByTestId('pin-error').parentElement).toHaveClass('bg-bg-elevated')
    rerender(<PinNotices opaque {...pinNoticeText(null)} onDismiss={() => {}} />)
    expect(document.querySelector('.bg-bg-elevated')).toBeNull()
  })
})

describe("a Bot's Pins tab whose list read failed", () => {
  it('shows an error, not the empty state', () => {
    render(<PinnedMessagesPanel pins={[]} loading={false} loadFailed slotKey="member-radar" onJumpToMessage={() => {}} onUnpin={() => {}} />)
    expect(screen.getByTestId('pins-load-error')).toHaveTextContent(i18nT('components.chatHistorySearch.preview_error'))
    expect(screen.queryByTestId('pins-empty-state')).toBeNull()
  })
})

describe("Put in composer from a Bot's Pins tab", () => {
  const ASK = { role: 'user', content: 'Check the logs', cls: '', ts: '2026-12-30T18:00:00+00:00', meta: { mid: 'u-1' } } as unknown as ChatMessage

  it("lands on the message and puts its text in the chat's draft once the row is loaded", () => {
    const show = vi.fn()
    let rows: ChatMessage[] = []
    const { store, rerender } = renderHookWithProviders(() => useCrewmateMessageJump('member-radar', show, true, rows, () => {}))
    act(() => { requestMessageJump({ slotKey: 'member-radar', ts: ASK.ts!, mid: 'u-1', fill: true }) })
    expect(show).toHaveBeenCalledWith({ ts: ASK.ts, mid: 'u-1' })
    expect(store.getState().chat.mainComposerAppend).toBeNull()
    // An older page brings the row in: the draft gets its text then.
    rows = [ASK]
    rerender()
    expect(store.getState().chat.mainComposerAppend).toEqual({ slot: 'member-radar', text: 'Check the logs' })
  })

  it('drops the fill when the walk to the row ends without it, so a later load leaves the draft alone', () => {
    let rows: ChatMessage[] = []
    let walking = true
    const { store, rerender } = renderHookWithProviders(() => useCrewmateMessageJump('member-radar', vi.fn(), walking, rows, () => {}))
    act(() => { requestMessageJump({ slotKey: 'member-radar', ts: ASK.ts!, mid: 'u-1', fill: true }) })
    // A page failed: the walk ends with the row still missing.
    walking = false
    rerender()
    rows = [ASK]
    rerender()
    expect(store.getState().chat.mainComposerAppend ?? null).toBeNull()
  })

  it("does not fill the draft from a decision card's answer", () => {
    const answer = { ...ASK, meta: { mid: 'u-1', decisionCardId: 'card-1' } } as unknown as ChatMessage
    const { store } = renderHookWithProviders(() => useCrewmateMessageJump('member-radar', vi.fn(), false, [answer], () => {}))
    act(() => { requestMessageJump({ slotKey: 'member-radar', ts: ASK.ts!, mid: 'u-1', fill: true }) })
    expect(store.getState().chat.mainComposerAppend ?? null).toBeNull()
  })

  it("goes to the chat's end, once it has rows, for a jump that names no message", () => {
    const show = vi.fn(), toEnd = vi.fn()
    let rows: ChatMessage[] = []
    const { rerender } = renderHookWithProviders(() => useCrewmateMessageJump('member-radar', show, false, rows, toEnd))
    act(() => { requestMessageJump({ slotKey: 'member-radar', ts: '' }) })
    expect(toEnd).not.toHaveBeenCalled()
    // Until then it holds the place a reply marked unread would take.
    expect(hasMessageJumpFor('member-radar')).toBe(true)
    rows = [ASK]
    rerender()
    expect(toEnd).toHaveBeenCalledOnce()
    expect(show).not.toHaveBeenCalled()
    expect(hasMessageJumpFor('member-radar')).toBe(false)
  })

  it("drops the place the reader left the chat at only for a jump to the chat's end", () => {
    const place = { key: 'row-1', top: 12 }
    saveScrollAnchor('pane:member-radar', place)
    act(() => { requestMessageJump({ slotKey: 'member-radar', ts: ASK.ts! }) })
    expect(loadScrollAnchor('pane:member-radar')).toEqual(place)
    act(() => { requestMessageJump({ slotKey: 'member-radar', ts: '' }) })
    expect(loadScrollAnchor('pane:member-radar')).toBeNull()
  })

  it('only lands on a pin without the fill', () => {
    const show = vi.fn()
    const { store } = renderHookWithProviders(() => useCrewmateMessageJump('member-radar', show, false, [ASK], () => {}))
    act(() => { requestMessageJump({ slotKey: 'member-radar', ts: ASK.ts!, mid: 'u-1' }) })
    expect(show).toHaveBeenCalled()
    expect(store.getState().chat.mainComposerAppend ?? null).toBeNull()
  })
})
