/**
 * Quote from a message's menus leaves the caret in the composer, so the next
 * key the user types lands there. The menus trap focus while open and hand it
 * back to their trigger as they close; a Quote that asked for the composer
 * before that ended on the More button (or the transcript), and typing went
 * nowhere until the composer was clicked.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import AssistantMessage from '../pages/chat/AssistantMessage'
import UserMessage from '../pages/chat/UserMessage'
import { revealComposer } from '../pages/chat/composerFocus'

vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))
vi.mock('../hooks/useSmoothStream', () => ({ useSmoothStream: (content: string) => content }))

const LONG = 'A completed reply that is comfortably longer than twenty characters.'
const composer = () => screen.getByTestId('composer') as HTMLTextAreaElement
const openMore = (testId: string) => fireEvent.pointerDown(screen.getByTestId(testId), { button: 0, ctrlKey: false, pointerType: 'mouse' })
const renderContent = (content: string) => <span>{content}</span>

function withComposer(message: React.ReactNode) {
  return render(<>{message}<textarea data-composer-input="" data-testid="composer" aria-label="Message input" /></>)
}

describe('Quote from a menu puts the caret in the composer', () => {
  it('from the reply More menu', async () => {
    const onQuote = vi.fn(() => revealComposer())
    // Regenerate holds the row seat, so Quote is in More.
    withComposer(<AssistantMessage content={LONG} isStreaming={false} slotRunning={false} onRegenerate={() => {}} onQuoteMessage={onQuote} />)
    openMore('assistant-more-actions')
    fireEvent.click(screen.getByTestId('quote-message-menu-item'))
    await waitFor(() => expect(onQuote).toHaveBeenCalledWith(LONG))
    await waitFor(() => expect(document.activeElement).toBe(composer()))
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  })

  it('from the reply right-click menu', async () => {
    const onQuote = vi.fn(() => revealComposer())
    withComposer(<AssistantMessage content={LONG} isStreaming={false} slotRunning={false} messageTs="t1" slotKey="chat-1" onQuoteMessage={onQuote} />)
    fireEvent.contextMenu(screen.getByTestId('message-bubble'))
    fireEvent.click(screen.getByTestId('message-context-quote'))
    await waitFor(() => expect(onQuote).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(document.activeElement).toBe(composer()))
  })

  it('from the user message More menu', async () => {
    const onQuote = vi.fn(() => revealComposer())
    // Reply in thread holds the row seat, so Quote is in More.
    withComposer(<UserMessage content="my earlier question" renderContent={renderContent} messageTs="t1" slotKey="chat-1" onReplyInThread={() => {}} onQuoteMessage={onQuote} />)
    openMore('user-more-actions')
    fireEvent.click(screen.getByTestId('quote-message-menu-item'))
    await waitFor(() => expect(onQuote).toHaveBeenCalledWith('my earlier question'))
    await waitFor(() => expect(document.activeElement).toBe(composer()))
  })

  it('from the user message right-click menu', async () => {
    const onQuote = vi.fn(() => revealComposer())
    withComposer(<UserMessage content="my earlier question" renderContent={renderContent} messageTs="t1" slotKey="chat-1" onQuoteMessage={onQuote} />)
    fireEvent.contextMenu(screen.getByText('my earlier question'))
    fireEvent.click(screen.getByTestId('message-context-quote'))
    await waitFor(() => expect(onQuote).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(document.activeElement).toBe(composer()))
  })

  it('any other pick still returns focus to the More button', async () => {
    const onPin = vi.fn()
    withComposer(<AssistantMessage content={LONG} isStreaming={false} slotRunning={false} messageTs="t1" slotKey="chat-1" onTogglePin={onPin} onQuoteMessage={() => revealComposer()} />)
    openMore('assistant-more-actions')
    fireEvent.click(screen.getByRole('menuitem', { name: 'Pin message' }))
    expect(onPin).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('assistant-more-actions')))
  })
})
