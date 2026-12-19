import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import React from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

// ── Mocks ──

const mockGet = vi.fn()
const mockPost = vi.fn()

vi.mock('../app-sdk/index', () => ({
  // The question-card poll is answered here so mockGet counts transcript reads only.
  useAppApi: () => ({ get: (p: string, ...a: unknown[]) => (p.endsWith('/question') ? Promise.resolve({ pending: [] }) : mockGet(p, ...a)), post: mockPost }),
  useAppInfo: () => ({ name: 'test-app', version: '0', permissions: { api: ['/api/chat'], events: [] } }),
}))

// The pending row the mocked list hands the embed with each press: its
// `approval_id` and `mid` are the request the card showed.
const MOCK_ROW_META = { approval_id: 'appr-1', mid: 'm-appr-1' }

interface MockChatMessageListProps {
  messages: unknown[]
  running: boolean
  onApprove?: (approvalId: string, decision: string, meta?: Record<string, unknown>) => void
  canTrust?: boolean
  /** The virtualized mount's slots: the embed's empty state renders above the rows. */
  transcript?: { aboveRows?: React.ReactNode }
}

// ChatEmbed imports ./ChatMessageList, which is ../app-sdk/ChatMessageList from this folder.
vi.mock('../app-sdk/ChatMessageList', () => ({
  default: ({ messages, running, onApprove, canTrust, transcript }: MockChatMessageListProps) => (
    <div data-testid="chat-message-list" data-count={messages.length} data-running={String(running)}
      data-can-approve={String(!!onApprove)} data-can-trust={String(!!canTrust)}>
      {transcript?.aboveRows}
      {onApprove && (
        <>
          <button data-testid="mock-approve" onClick={() => onApprove('appr-1', 'approved', MOCK_ROW_META)}>approve</button>
          <button data-testid="mock-trust" onClick={() => onApprove('appr-1', 'trust', MOCK_ROW_META)}>trust</button>
        </>
      )}
    </div>
  ),
}))

import ChatEmbed from '../app-sdk/ChatEmbed'

let queryClient: QueryClient

function renderWithProviders(ui: React.ReactElement) {
  return render(
    React.createElement(QueryClientProvider, { client: queryClient }, ui)
  )
}

beforeEach(() => {
  vi.restoreAllMocks()
  // vitest 4's restoreAllMocks no longer clears standalone vi.fn() call history
  // (mockGet/mockPost), so clear it explicitly or calls leak across tests.
  vi.clearAllMocks()
  vi.useFakeTimers()
  // jsdom doesn't implement scrollIntoView
  Element.prototype.scrollIntoView = vi.fn()
  // Default: return empty slot data
  mockGet.mockResolvedValue({ messages: [], running: false, title: '' })
  mockPost.mockResolvedValue({ ok: true })
  queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('ChatEmbed', () => {
  describe('rendering', () => {
    it('renders message input with aria-label', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })
      expect(screen.getByLabelText('Chat message')).toBeInTheDocument()
    })

    it('renders send button with aria-label', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })
      expect(screen.getByLabelText('Send message')).toBeInTheDocument()
    })

    it('shows custom placeholder', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" placeholder="Ask me anything..." />)
      })
      expect(screen.getByPlaceholderText('Ask me anything...')).toBeInTheDocument()
    })

    it('shows default placeholder when none provided', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })
      expect(screen.getByPlaceholderText('Message...')).toBeInTheDocument()
    })

    it('renders no composer controls slot when the host passes none', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })
      expect(screen.queryByTestId('chat-embed-composer-controls')).not.toBeInTheDocument()
    })

    it.each([[false], [null]])('renders no composer controls slot for %s', async (value) => {
      // A host's `cond && <Picker/>` hands over false; nothing may render for it.
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" composerControls={value} />)
      })
      expect(screen.queryByTestId('chat-embed-composer-controls')).not.toBeInTheDocument()
    })

    it('draws a 0 inside the composer controls slot, not loose in the row', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" composerControls={0} />)
      })
      expect(screen.getByTestId('chat-embed-composer-controls')).toHaveTextContent('0')
    })

    it('renders composerControls on the left of the composer row, before the draft and Send', async () => {
      await act(async () => {
        renderWithProviders(
          <ChatEmbed slotKey="slot-1" composerControls={<button type="button">Mode: Normal</button>} />,
        )
      })
      const slot = screen.getByTestId('chat-embed-composer-controls')
      const control = screen.getByRole('button', { name: 'Mode: Normal' })
      expect(slot).toContainElement(control)
      const draft = screen.getByLabelText('Chat message')
      const send = screen.getByLabelText('Send message')
      // Same row as the draft and Send, ahead of both in document order.
      expect(slot.parentElement).toBe(send.parentElement)
      expect(slot.compareDocumentPosition(draft) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      expect(slot.compareDocumentPosition(send) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      // Sideways scroll draws no scrollbar, so the 32px row height stays the
      // controls' and nothing is clipped top or bottom.
      expect(slot).toHaveClass('h-8', 'overflow-x-auto', 'overflow-y-hidden', '[scrollbar-width:none]', '[&::-webkit-scrollbar]:hidden')
    })

    it('shows agent label when agent prop provided', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" agent="privacy-dev" />)
      })
      expect(screen.getByText('privacy-dev')).toBeInTheDocument()
    })

    it('shows session ready message when no messages and not running', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })
      // React Query delivers the first read through its notification timer.
      await act(async () => { await vi.advanceTimersToNextTimerAsync() })
      expect(screen.getByText('Session ready. Type a message to start.')).toBeInTheDocument()
    })

    it('does not show session ready message when running', async () => {
      mockGet.mockResolvedValue({ messages: [], running: true, title: '' })
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })
      // Advance timers so React Query's internal scheduling fires, then flush microtasks
      await act(async () => {
        vi.advanceTimersByTime(100)
      })
      expect(screen.queryByText('Session ready. Type a message to start.')).toBeNull()
    })
  })

  describe('send behavior', () => {
    it('send button is disabled when input is empty', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })
      expect(screen.getByLabelText('Send message')).toBeDisabled()
    })

    it('send button is enabled when input has text', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })
      const input = screen.getByLabelText('Chat message')
      await act(async () => {
        fireEvent.change(input, { target: { value: 'hello' } })
      })
      expect(screen.getByLabelText('Send message')).not.toBeDisabled()
    })

    it('clears input after send', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })
      const input = screen.getByLabelText('Chat message') as HTMLInputElement

      await act(async () => {
        fireEvent.change(input, { target: { value: 'test message' } })
      })

      expect(input.value).toBe('test message')

      await act(async () => {
        fireEvent.click(screen.getByLabelText('Send message'))
      })

      // Input should be cleared immediately
      expect(input.value).toBe('')
    })

    it('disables input while sending', async () => {
      // Make post hang so sending stays true
      let resolvePost: () => void = () => {}
      mockPost.mockReturnValue(new Promise<void>(r => { resolvePost = r }))

      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })
      const input = screen.getByLabelText('Chat message') as HTMLInputElement

      await act(async () => {
        fireEvent.change(input, { target: { value: 'hello' } })
      })

      await act(async () => {
        fireEvent.click(screen.getByLabelText('Send message'))
      })

      // While sending, input is disabled
      expect(input).toBeDisabled()

      // Resolve the hanging promise
      await act(async () => {
        resolvePost()
      })
      // Advance timers so React Query processes the mutation settlement
      await act(async () => {
        vi.advanceTimersByTime(100)
      })

      expect(input).not.toBeDisabled()
    })

    it('sends message with correct params via API', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" agent="test-agent" />)
      })

      await act(async () => {
        fireEvent.change(screen.getByLabelText('Chat message'), { target: { value: 'hello world' } })
      })

      await act(async () => {
        fireEvent.click(screen.getByLabelText('Send message'))
      })

      // `?ws=1` selects the JSON receipt the shared transport reads; the scoped
      // path check ignores the query, so the app's `/api/chat` grant still covers it.
      expect(mockPost).toHaveBeenCalledWith('/api/chat?ws=1', {
        message: 'hello world',
        slot: 'slot-1',
        agent: 'test-agent',
        // The host app, which the gateway records on a conversation this send begins.
        embed_app: 'test-app',
        // Client-minted correlation id, same convention as ChatPage/ChatPane.
        meta: { sendId: expect.stringMatching(/^s-/) },
      })
    })

    it('does not send empty or whitespace-only messages', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })

      await act(async () => {
        fireEvent.change(screen.getByLabelText('Chat message'), { target: { value: '   ' } })
      })

      // Button should be disabled for whitespace-only input
      expect(screen.getByLabelText('Send message')).toBeDisabled()
    })

    it('sends on Enter key press (not Shift+Enter)', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })
      const input = screen.getByLabelText('Chat message')

      await act(async () => {
        fireEvent.change(input, { target: { value: 'hello' } })
      })

      await act(async () => {
        fireEvent.keyDown(input, { key: 'Enter', shiftKey: false })
      })

      expect(mockPost).toHaveBeenCalledWith('/api/chat?ws=1', expect.objectContaining({
        message: 'hello',
      }))
    })

    it('keeps a Shift+Enter newline in the draft instead of sending', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })
      const input = screen.getByLabelText('Chat message')

      await act(async () => {
        fireEvent.change(input, { target: { value: 'hello' } })
      })

      const shiftEnter = new KeyboardEvent('keydown', {
        key: 'Enter',
        shiftKey: true,
        bubbles: true,
        cancelable: true,
      })
      await act(async () => {
        input.dispatchEvent(shiftEnter)
        if (!shiftEnter.defaultPrevented) {
          fireEvent.input(input, { target: { value: 'hello\n' } })
        }
      })

      expect(shiftEnter.defaultPrevented).toBe(false)
      expect(input).toHaveValue('hello\n')
      expect(mockPost).not.toHaveBeenCalled()
    })

    it('does not send the Enter that commits an IME candidate', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })
      const input = screen.getByLabelText('Chat message')

      await act(async () => {
        fireEvent.change(input, { target: { value: '你好' } })
        fireEvent.compositionStart(input)
        fireEvent.keyDown(input, { key: 'Enter' })
      })

      expect(input).toHaveValue('你好')
      expect(mockPost).not.toHaveBeenCalled()
    })

    it('grows to the shared height cap, then keeps vertical scrolling', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })
      const input = screen.getByLabelText('Chat message') as HTMLTextAreaElement
      Object.defineProperty(input, 'scrollHeight', { value: 9999, configurable: true })

      await act(async () => {
        fireEvent.change(input, { target: { value: 'a long multi-line draft' } })
      })

      expect(input).toBeInstanceOf(HTMLTextAreaElement)
      expect(input.style.height).toBe('240px')
      expect(input).toHaveClass('overflow-y-auto')
    })

    it('caps the auto-grow at composerMaxHeight when a fixed-height host passes one', async () => {
      // A host that boxes the embed at a fixed height (an incident chat in a
      // 420px panel) cannot afford the shared 240px cap: a maxed-out draft would take
      // more than half the box. The prop is forwarded to the draft hook as its
      // cap; the resting size is the element's own CSS floor and is not touched.
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" composerMaxHeight={160} />)
      })
      const input = screen.getByLabelText('Chat message') as HTMLTextAreaElement
      Object.defineProperty(input, 'scrollHeight', { value: 9999, configurable: true })

      await act(async () => {
        fireEvent.change(input, { target: { value: 'a long multi-line draft' } })
      })

      expect(input.style.height).toBe('160px')
    })

    it('lets a draft below composerMaxHeight grow to its own content height', async () => {
      // The prop is a cap, not a fixed height: a short draft still sizes to its
      // content, so the prop cannot be implemented as a constant height.
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" composerMaxHeight={160} />)
      })
      const input = screen.getByLabelText('Chat message') as HTMLTextAreaElement
      Object.defineProperty(input, 'scrollHeight', { value: 76, configurable: true })

      await act(async () => {
        fireEvent.change(input, { target: { value: 'three\nshort\nlines' } })
      })

      expect(input.style.height).toBe('76px')
    })
  })

  describe('onSend routing', () => {
    it('routes the composer through onSend instead of POST /api/chat', async () => {
      // POST /api/chat keys off slotKey alone and CREATES the slot when it is
      // missing -- with no app ownership and no project. A host app that owns its
      // slots must be able to keep sends on its own endpoint, so a stale tab
      // cannot resurrect an unscoped session.
      const onSend = vi.fn().mockResolvedValue(undefined)
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" onSend={onSend} />)
      })
      await act(async () => {
        fireEvent.change(screen.getByLabelText('Chat message'), { target: { value: 'hi' } })
      })
      await act(async () => {
        fireEvent.click(screen.getByLabelText('Send message'))
      })

      expect(onSend).toHaveBeenCalledWith('hi', { sendId: expect.any(String) })
      expect(mockPost).not.toHaveBeenCalledWith('/api/chat?ws=1', expect.anything())
    })

    it('still posts to /api/chat when no onSend is supplied', async () => {
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })
      await act(async () => {
        fireEvent.change(screen.getByLabelText('Chat message'), { target: { value: 'hi' } })
      })
      await act(async () => {
        fireEvent.click(screen.getByLabelText('Send message'))
      })

      expect(mockPost).toHaveBeenCalledWith(
        '/api/chat?ws=1',
        expect.objectContaining({ message: 'hi', slot: 'slot-1' }),
      )
    })
  })

  describe('polling', () => {
    it('loads messages on mount', async () => {
      mockGet.mockResolvedValue({
        messages: [{ role: 'user', content: 'hi', cls: '' }],
        running: false,
        title: 'Session',
      })

      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="test-slot" />)
      })

      // Bounded to one page (P5-e): the newest EMBED_PAGE_LIMIT rows, never the whole slot.
      expect(mockGet).toHaveBeenCalledWith('/api/chat/slots/' + encodeURIComponent('test-slot') + '?limit=200&cursor=1')
    })

    it('polls at 5000ms interval when idle', async () => {
      mockGet.mockResolvedValue({ messages: [], running: false, title: '' })

      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })

      mockGet.mockClear()

      await act(async () => {
        vi.advanceTimersByTime(5000)
      })

      expect(mockGet).toHaveBeenCalledTimes(1)
    })

    it('polls at 1000ms interval when running', async () => {
      mockGet.mockResolvedValue({ messages: [], running: true, title: '' })

      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })

      // Flush the initial loadMessages promise to let running=true settle into state
      await act(async () => {
        await Promise.resolve()
      })

      mockGet.mockClear()

      await act(async () => {
        vi.advanceTimersByTime(1000)
      })

      // Should have polled after 1000ms (fast rate)
      expect(mockGet).toHaveBeenCalled()
    })

    it.each([
      { name: 'a fresh session', messages: [], label: 'New session' },
      { name: 'a resumed session', messages: [{ role: 'user', content: 'Earlier turn', cls: '' }], label: 'Untitled session' },
    ])('replaces the untitled label after polling $name without remounting', async ({ messages, label }) => {
      mockGet.mockResolvedValue({ messages, running: false })
      const slotKey = 'coder-untitled'
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey={slotKey} />)
      })
      // React Query delivers the first read through its notification timer.
      await act(async () => { await vi.advanceTimersToNextTimerAsync() })
      expect(mockGet).toHaveBeenCalledTimes(1)
      const header = screen.getByTestId('chat-embed-title')
      expect(header).toHaveTextContent(new RegExp(`^${label}$`))
      expect(header).toHaveAttribute('title', slotKey)
      expect(screen.queryByText(slotKey)).toBeNull()

      mockGet.mockResolvedValue({ messages, running: false, title: 'Trip planning' })
      // Step the real query scheduler until its next poll, without copying its cadence.
      for (let step = 0; step < 20 && mockGet.mock.calls.length < 2; step++) {
        await act(async () => { await vi.advanceTimersToNextTimerAsync() })
      }
      expect(mockGet).toHaveBeenCalledTimes(2)
      // React Query delivers the settled result through its notification timer.
      await act(async () => { await vi.advanceTimersToNextTimerAsync() })
      expect(screen.getByTestId('chat-embed-title')).toBe(header)
      expect(header).toHaveTextContent(/^Trip planning$/)
      expect(screen.queryByText(label)).toBeNull()
      expect(screen.queryByText(slotKey)).toBeNull()
    })

    it('shows streaming indicator when running', async () => {
      mockGet.mockResolvedValue({ messages: [], running: true, title: 'My Session' })

      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })

      // Advance timers so React Query's internal scheduling fires
      await act(async () => {
        vi.advanceTimersByTime(100)
      })

      expect(screen.getByText('streaming')).toBeInTheDocument()
    })

    it('shows title from API data', async () => {
      mockGet.mockResolvedValue({ messages: [], running: false, title: 'My Custom Title' })

      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })

      // Advance timers so React Query's internal scheduling fires
      await act(async () => {
        vi.advanceTimersByTime(100)
      })

      expect(screen.getByText('My Custom Title')).toBeInTheDocument()
    })

    it('shows "New session" when no title, with the slotKey only as the hover title', async () => {
      mockGet.mockResolvedValue({ messages: [], running: false })

      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="fallback-slot" />)
      })
      await act(async () => { await vi.advanceTimersToNextTimerAsync() })

      expect(screen.getByText('New session')).toHaveAttribute('title', 'fallback-slot')
      expect(screen.queryByText('fallback-slot')).toBeNull()
    })
  })

  describe('error handling', () => {
    it('tolerates loadMessages failure gracefully', async () => {
      mockGet.mockRejectedValue(new Error('Network error'))

      // Should not throw
      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })

      // Component still renders
      expect(screen.getByLabelText('Chat message')).toBeInTheDocument()
    })

    it('tolerates send failure gracefully (SSE response expected)', async () => {
      mockPost.mockRejectedValue(new Error('JSON parse error'))

      await act(async () => {
        renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      })

      await act(async () => {
        fireEvent.change(screen.getByLabelText('Chat message'), { target: { value: 'test' } })
      })

      // Should not throw
      await act(async () => {
        fireEvent.click(screen.getByLabelText('Send message'))
      })

      // Advance timers so React Query processes the rejected promise chain
      await act(async () => {
        vi.advanceTimersByTime(100)
      })

      expect((screen.getByLabelText('Chat message') as HTMLInputElement).disabled).toBe(false)
    })
  })
})

describe('ChatEmbed follow-up options', () => {
  // Regression for #3304: ChatMessageList strips `[OPTIONS: a | b]` markers out of
  // the rendered prose, but ChatEmbed never offered those choices anywhere else --
  // an agent's follow-up question left the embedding app's user with nothing to
  // click, unlike the main chat and side panel which render a row of pills.
  it('renders a follow-up pill for each option in the last assistant turn', async () => {
    mockGet.mockResolvedValue({
      messages: [{ role: 'assistant', content: 'Next step? [OPTIONS: Run tests | Skip]' }],
      running: false,
      title: '',
    })
    await act(async () => {
      renderWithProviders(<ChatEmbed slotKey="slot-1" />)
    })
    await act(async () => {
      vi.advanceTimersByTime(100)
    })
    expect(screen.getByText('Run tests')).toBeInTheDocument()
    expect(screen.getByText('Skip')).toBeInTheDocument()
  })

  it('renders no follow-up bar when the last turn carries no options', async () => {
    mockGet.mockResolvedValue({
      messages: [{ role: 'assistant', content: 'Just a plain reply.' }],
      running: false,
      title: '',
    })
    await act(async () => {
      renderWithProviders(<ChatEmbed slotKey="slot-1" />)
    })
    await act(async () => {
      vi.advanceTimersByTime(100)
    })
    expect(screen.queryByText('Run tests')).toBeNull()
  })

  it('suppresses the follow-up bar while the turn is still streaming', async () => {
    mockGet.mockResolvedValue({
      messages: [{ role: 'assistant', content: 'Next step? [OPTIONS: Run tests | Skip]' }],
      running: true,
      title: '',
    })
    await act(async () => {
      renderWithProviders(<ChatEmbed slotKey="slot-1" />)
    })
    await act(async () => {
      vi.advanceTimersByTime(100)
    })
    expect(screen.queryByText('Run tests')).toBeNull()
  })

  it('a later user message clears the previous turn\'s options', async () => {
    mockGet.mockResolvedValue({
      messages: [
        { role: 'assistant', content: 'Next step? [OPTIONS: Run tests | Skip]' },
        { role: 'user', content: 'Run tests' },
      ],
      running: false,
      title: '',
    })
    await act(async () => {
      renderWithProviders(<ChatEmbed slotKey="slot-1" />)
    })
    await act(async () => {
      vi.advanceTimersByTime(100)
    })
    expect(screen.queryByText('Run tests')).toBeNull()
  })

  it('picking an option edits the draft instead of sending immediately', async () => {
    mockGet.mockResolvedValue({
      messages: [{ role: 'assistant', content: 'Next step? [OPTIONS: Run tests | Skip]' }],
      running: false,
      title: '',
    })
    await act(async () => {
      renderWithProviders(<ChatEmbed slotKey="slot-1" />)
    })
    await act(async () => {
      vi.advanceTimersByTime(100)
    })
    const input = screen.getByLabelText('Chat message') as HTMLInputElement

    // Chip clicks are debounced 220ms (so a double-click can still fire the
    // distinct "send now" gesture) whenever onSend is supplied, as it is here.
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Run tests' }))
      vi.advanceTimersByTime(250)
    })

    expect(input.value).toBe('Run tests')
    expect(mockPost).not.toHaveBeenCalledWith('/api/chat?ws=1', expect.anything())
  })

  it('picking an option twice removes it from the draft again', async () => {
    mockGet.mockResolvedValue({
      messages: [{ role: 'assistant', content: 'Next step? [OPTIONS: Run tests | Skip]' }],
      running: false,
      title: '',
    })
    await act(async () => {
      renderWithProviders(<ChatEmbed slotKey="slot-1" />)
    })
    await act(async () => {
      vi.advanceTimersByTime(100)
    })
    const input = screen.getByLabelText('Chat message') as HTMLInputElement

    // Chip clicks are debounced 220ms (so a double-click can still fire the
    // distinct "send now" gesture) whenever onSend is supplied, as it is here.
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Run tests' }))
      vi.advanceTimersByTime(250)
    })
    expect(input.value).toBe('Run tests')

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Run tests' }))
      vi.advanceTimersByTime(250)
    })
    expect(input.value).toBe('')
  })

  // #18013: a single-select `[OPTION:]` pick REPLACES the previous one rather than
  // joining it, matching the main chat and chat pane. ChatEmbed used to join
  // because it drove useComposerDraft without the offer's select mode.
  it('a single-select [OPTION:] pick replaces the previous pick', async () => {
    mockGet.mockResolvedValue({
      messages: [{ role: 'assistant', content: 'Pick one. [OPTION: Go | Go All | Cancel]' }],
      running: false,
      title: '',
    })
    await act(async () => {
      renderWithProviders(<ChatEmbed slotKey="slot-1" />)
    })
    await act(async () => {
      vi.advanceTimersByTime(100)
    })
    const input = screen.getByLabelText('Chat message') as HTMLInputElement

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Go' }))
      vi.advanceTimersByTime(250)
    })
    expect(input.value).toBe('Go')

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
      vi.advanceTimersByTime(250)
    })
    // Replaced, not joined: NOT "Go, Cancel".
    expect(input.value).toBe('Cancel')
    expect(mockPost).not.toHaveBeenCalledWith('/api/chat', expect.anything())
  })

})

describe('ChatEmbed approvals', () => {
  // An embedded agent that hits a permission prompt must be actionable. The
  // group header only renders Approve/Reject when an onApprove handler is
  // supplied; the embed used to supply none, so "Approval needed" was a dead
  // label and the worker blocked until the runner timed out.
  it('supplies an approval handler to the message list', async () => {
    await act(async () => {
      renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(screen.getByTestId('chat-message-list')).toHaveAttribute('data-can-approve', 'true')
  })

  it('POSTs the decision to the slot approval endpoint with the row\'s native target', async () => {
    await act(async () => {
      renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      await vi.advanceTimersByTimeAsync(0)
    })
    await act(async () => {
      screen.getByTestId('mock-approve').click()
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(mockPost).toHaveBeenCalledWith('/api/chat/slots/slot-1/approve', {
      action: 'approved',
      origin: 'native',
      request_id: 'appr-1',
      request_mid: 'm-appr-1',
    })
  })

  // Regression: /api/approvals/{id}/{action} accepts only approve|reject, so
  // routing 'trust' through it downgraded the decision to a one-shot approve --
  // the card read "Trusted" while the next tool call prompted again. The slot
  // endpoint carries the decision verbatim.
  it('sends Trust as trust, not as a plain approve', async () => {
    await act(async () => {
      renderWithProviders(<ChatEmbed slotKey="slot-1" />)
      await vi.advanceTimersByTimeAsync(0)
    })
    // The embed must DECLARE the trust tier: CollapsibleToolGroup is fail-closed
    // and only renders the Trust button on a canTrust mount (#5434). Dropping
    // the flag would silently remove Trust from every embedded approval row.
    expect(screen.getByTestId('chat-message-list').dataset.canTrust).toBe('true')
    await act(async () => {
      screen.getByTestId('mock-trust').click()
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(mockPost).toHaveBeenCalledWith('/api/chat/slots/slot-1/approve', {
      action: 'trust',
      origin: 'native',
      request_id: 'appr-1',
      request_mid: 'm-appr-1',
    })
    expect(mockPost).not.toHaveBeenCalledWith(expect.stringContaining('/api/approvals/'), expect.anything())
  })
})

