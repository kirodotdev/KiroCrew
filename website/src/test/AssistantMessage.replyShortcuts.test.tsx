import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, act } from '@testing-library/react'
import AssistantMessage from '../pages/chat/AssistantMessage'
import { requestReplyAction } from '../lib/panelToggleShortcuts'

vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))
vi.mock('../hooks/useSmoothStream', () => ({ useSmoothStream: (content: string) => content }))
vi.mock('../utils/clipboard', () => ({
  copyToClipboard: vi.fn().mockResolvedValue(true),
  copyRichToClipboard: vi.fn().mockResolvedValue(true),
}))
import { copyRichToClipboard, copyToClipboard } from '../utils/clipboard'

/* The reply's half of the reply shortcuts (#56008), wired through AssistantMessage:
   only a finished reply its host names the latest answers, and each copy shows its done state. */

const REPLY = 'Run `gh secret set X` and tell me.'
const FINISHED = { content: REPLY, isStreaming: false, slotRunning: false, messageTs: 't1', replyShortcuts: (ts: string | undefined) => ts === 't1' }

beforeEach(() => {
  vi.mocked(copyToClipboard).mockReset().mockResolvedValue(true)
  vi.mocked(copyRichToClipboard).mockReset().mockResolvedValue(true)
})

const ask = (action: Parameters<typeof requestReplyAction>[0]) => {
  let claimed = false
  act(() => { claimed = requestReplyAction(action, false) })
  return claimed
}

describe('AssistantMessage reply shortcuts', () => {
  it('copies a finished reply as Markdown and fills its mounted status region', async () => {
    render(<AssistantMessage {...FINISHED} onQuoteMessage={() => {}} />)
    // Mounted empty before the press, so the copy's text is announced.
    expect(screen.getByTestId('reply-shortcut-status')).toHaveTextContent('')
    expect(ask('copy-markdown')).toBe(true)
    await act(async () => {})
    expect(copyToClipboard).toHaveBeenCalledWith(REPLY)
    expect(screen.getByTestId('reply-shortcut-status')).toHaveTextContent('Copied as Markdown')
  })

  it('copies as rich text through the rich writer', async () => {
    render(<AssistantMessage {...FINISHED} onQuoteMessage={() => {}} />)
    expect(ask('copy-rich')).toBe(true)
    await act(async () => {})
    expect(copyRichToClipboard).toHaveBeenCalledTimes(1)
    expect(copyToClipboard).not.toHaveBeenCalled()
  })

  it('shows a visible mark where Copy sits in More', async () => {
    render(<AssistantMessage {...FINISHED} onSpeak={() => {}} />)
    expect(ask('copy-markdown')).toBe(true)
    await act(async () => {})
    expect(screen.getByTestId('copy-done')).toHaveTextContent('Copied as Markdown')
  })

  it('quotes only when the reply offers Quote', () => {
    const quote = vi.fn()
    const { unmount } = render(<AssistantMessage {...FINISHED} onQuoteMessage={quote} />)
    expect(ask('quote')).toBe(true)
    expect(quote).toHaveBeenCalledWith(REPLY)
    unmount()
    render(<AssistantMessage {...FINISHED} />)
    expect(ask('quote')).toBe(false)
  })

  it.each([
    ['streaming', { isStreaming: true }],
    ['its host gives no test', { replyShortcuts: undefined }],
    ['it is not the latest reply', { messageTs: 't0' }],
  ])('does not answer while %s', (_name, props) => {
    render(<AssistantMessage {...FINISHED} onQuoteMessage={() => {}} {...props} />)
    expect(ask('copy-markdown')).toBe(false)
    expect(copyToClipboard).not.toHaveBeenCalled()
  })
})
