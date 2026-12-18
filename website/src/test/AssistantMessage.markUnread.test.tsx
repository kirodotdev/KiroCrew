/**
 * Mark unread from here on a finished reply: the entry follows Pin in More and
 * in the right-click menu, turns into Mark as read on the marked reply, and the
 * reply keeps an Unread mark on screen, whose hover tip says it is kept in this
 * tab only. A host that passes no handler gets neither.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, render, screen, fireEvent } from '@testing-library/react'
import type { ComponentProps } from 'react'
import AssistantMessage from '../pages/chat/AssistantMessage'
import { i18nT } from '../i18n/t'
import { OPEN_DELAY_MS } from '../components/InstantTip'
import { waitForMenuFocusRestore } from './focusRestore'

vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))
vi.mock('../hooks/useSmoothStream', () => ({ useSmoothStream: (content: string) => content }))

const REPLY = 'A completed reply that is comfortably longer than twenty characters.'
const row = (props: Partial<ComponentProps<typeof AssistantMessage>> = {}) =>
  render(<AssistantMessage content={REPLY} isStreaming={false} slotRunning={false} messageTs="t2" slotKey="chat-a" onQuoteMessage={() => {}} onTogglePin={() => {}} onToggleUnread={() => {}} {...props} />)
const openMore = () => fireEvent.pointerDown(screen.getByTestId('assistant-more-actions'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
const ids = () => screen.getAllByRole('menuitem').map(i => i.getAttribute('data-testid'))

describe('Mark unread from here on a reply', () => {
  it('follows Pin in More and calls the handler', () => {
    const onToggleUnread = vi.fn()
    row({ onToggleUnread })
    openMore()
    const items = ids()
    expect(items[items.indexOf('pin-menu-item') + 1]).toBe('unread-menu-item')
    const item = screen.getByTestId('unread-menu-item')
    expect(item).toHaveTextContent(i18nT('pages.chat.unreadMark.mark_unread_from_here'))
    expect(item).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(item)
    expect(onToggleUnread).toHaveBeenCalledTimes(1)
  })

  it('follows Pin in the right-click menu and calls the handler', async () => {
    const onToggleUnread = vi.fn()
    row({ onToggleUnread })
    fireEvent.contextMenu(screen.getByTestId('message-bubble'))
    const items = ids()
    expect(items[items.indexOf('message-context-pin') + 1]).toBe('message-context-unread')
    const item = screen.getByTestId('message-context-unread')
    expect(item).toHaveTextContent(i18nT('pages.chat.unreadMark.mark_unread_from_here'))
    fireEvent.click(item)
    expect(onToggleUnread).toHaveBeenCalledTimes(1)
    await waitForMenuFocusRestore()
  })

  it('reads Mark as read in both menus on the marked reply', () => {
    row({ markedUnread: true })
    openMore()
    const item = screen.getByTestId('unread-menu-item')
    expect(item).toHaveTextContent(i18nT('components.sessionActionsMenu.mark_as_read'))
    expect(item).toHaveAttribute('aria-pressed', 'true')
    fireEvent.keyDown(item, { key: 'Escape' })
    fireEvent.contextMenu(screen.getByTestId('message-bubble'))
    expect(screen.getByTestId('message-context-unread')).toHaveTextContent(i18nT('components.sessionActionsMenu.mark_as_read'))
  })

  it('is absent from both menus when the host passes no handler', () => {
    row({ onToggleUnread: undefined })
    openMore()
    expect(ids()).toContain('pin-menu-item')
    expect(screen.queryByTestId('unread-menu-item')).toBeNull()
    fireEvent.keyDown(screen.getByTestId('pin-menu-item'), { key: 'Escape' })
    fireEvent.contextMenu(screen.getByTestId('message-bubble'))
    expect(screen.getByTestId('message-context-pin')).toBeInTheDocument()
    expect(screen.queryByTestId('message-context-unread')).toBeNull()
  })

  it('is absent on a reply with no stored timestamp', () => {
    row({ messageTs: undefined })
    openMore()
    expect(screen.queryByTestId('unread-menu-item')).toBeNull()
  })

  it('is absent while the reply is streaming: no More menu, and the right-click menu leaves it out', () => {
    row({ isStreaming: true })
    expect(screen.queryByTestId('assistant-more-actions')).toBeNull()
    expect(screen.queryByTestId('unread-menu-item')).toBeNull()
    fireEvent.contextMenu(screen.getByTestId('message-bubble'))
    expect(screen.getByTestId('message-context-pin')).toBeInTheDocument()
    expect(screen.queryByTestId('message-context-unread')).toBeNull()
  })
})

describe('the Unread mark under a reply', () => {
  it('shows on the marked reply only, outside the hover-revealed action row', () => {
    const { rerender } = row()
    expect(screen.queryByTestId('unread-mark')).toBeNull()
    rerender(<AssistantMessage content={REPLY} isStreaming={false} slotRunning={false} messageTs="t2" markedUnread />)
    const mark = screen.getByTestId('unread-mark')
    expect(mark.textContent).toBe(i18nT('pages.chat.unreadMark.unread'))
    // A label, not a control: Mark as read is in the menu.
    expect(mark.tagName).toBe('SPAN')
    expect(mark.closest('[data-message-actions]')).toBeNull()
  })

  it('says on hover, and in its description, that it is kept in this tab only', () => {
    vi.useFakeTimers()
    try {
      row({ markedUnread: true })
      const mark = screen.getByTestId('unread-mark')
      expect(mark).toHaveAccessibleDescription(i18nT('pages.chat.unreadMark.only_in_this_tab'))
      expect(mark).not.toHaveAttribute('title')
      fireEvent.mouseEnter(mark.closest('[data-hover-tip]') as HTMLElement)
      act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
      expect(screen.getByRole('tooltip')).toHaveTextContent(i18nT('pages.chat.unreadMark.only_in_this_tab'))
    } finally {
      vi.useRealTimers()
    }
  })

  it('sits beside the Pinned mark on a reply that is both', () => {
    row({ markedUnread: true, pinned: true })
    expect(screen.getByTestId('pinned-mark')).toBeInTheDocument()
    expect(screen.getByTestId('unread-mark')).toBeInTheDocument()
  })
})
