/**
 * A finished reply in a Bot's chat offers Copy link, Pin and Mark unread in
 * its More menu, like a reply in a Sessions chat (#63176). The crewmate
 * `assistant` entry hands the host's `rowActions` to the shared bubble. Quote
 * is offered as in the Bot's chat, which puts these entries in More.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, cleanup, fireEvent } from '@testing-library/react'
import type { ChatMessage } from '../types'
import { mergeRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import { createTranscriptRenderers, type CrewmateRowActions } from '../pages/chat/transcriptRenderers'
import { PinNotices } from '../pages/chat/page/ChatPaneNotices'
import { pinNoticeText } from '../pages/chat/page/transcriptPins'
import { i18nT } from '../i18n/t'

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
  })
})
