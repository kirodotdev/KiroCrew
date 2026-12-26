/**
 * Selecting text in an embedded chat's reply offers Quote, as the dashboard
 * chat does: the embed hands its reply rows the shared selection Quote
 * (chat-core/composer/selectionActions), the words land in the embed's own
 * draft as `>` lines with the transit flight, and there is no Ask, because the
 * Side Chat is the dashboard's and an embed has none to open.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, waitFor, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

type AssistantProps = {
  content: string
  onQuote?: (text: string, rect: DOMRect) => void
  onAsk?: (text: string, rect: DOMRect) => void
}
let assistantProps: AssistantProps | null = null
vi.mock('../pages/chat/AssistantMessage', () => ({
  default: (props: AssistantProps) => { assistantProps = props; return <div data-testid="assistant-stub">{props.content}</div> },
}))
vi.mock('../components/FlyingQuote', () => ({
  default: ({ text }: { text: string }) => <div data-testid="flying-quote">{text}</div>,
}))

const mockGet = vi.fn()
const mockPost = vi.fn()
vi.mock('../app-sdk/index', () => ({
  useAppApi: () => ({ get: mockGet, post: mockPost }),
  useAppInfo: () => ({ name: 'test-app', version: '0', permissions: { api: ['/api/chat'], events: [] } }),
}))

import ChatEmbed from '../app-sdk/ChatEmbed'
import { __resetForTests as resetDrafts, loadDrafts, saveDrafts, setDraft } from '../utils/chatDrafts'

const REPLY = 'The deploy key rotates every ninety days.'
const TRANSCRIPT = {
  running: false,
  title: 'Keys',
  messages: [
    { role: 'user', content: 'When does the key rotate?', cls: '', ts: '2026-01-01T00:00:01Z', meta: { mid: 'm1' } },
    { role: 'assistant', content: REPLY, cls: '', ts: '2026-01-01T00:00:02Z', meta: { mid: 'm2' } },
  ],
}
const rect = { top: 10, left: 20, width: 5, height: 5 } as DOMRect

beforeEach(() => {
  assistantProps = null
  localStorage.clear()
  resetDrafts()
  Element.prototype.scrollIntoView = vi.fn()
  mockGet.mockResolvedValue(TRANSCRIPT)
  mockPost.mockResolvedValue({})
})

afterEach(() => {
  vi.useRealTimers()
  vi.clearAllMocks()
})

async function replyProps(): Promise<AssistantProps> {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  await act(async () => {
    render(<QueryClientProvider client={client}><ChatEmbed slotKey="embed-s1" /></QueryClientProvider>)
  })
  await screen.findByTestId('assistant-stub')
  await waitFor(() => expect(assistantProps).not.toBeNull())
  return assistantProps!
}

/** The full chat, in another tab, saves the slot's draft at `at`. */
function saveElsewhere(text: string, at: string) {
  vi.setSystemTime(new Date(at))
  const drafts = loadDrafts()
  setDraft(drafts, 'embed-s1', text)
  saveDrafts(drafts)
}

const composer = () => screen.getByRole('textbox', { name: 'Chat message' }) as HTMLTextAreaElement

describe('ChatEmbed selection Quote', () => {
  it('hands the reply row a selection Quote and no Ask', async () => {
    const props = await replyProps()
    expect(typeof props.onQuote).toBe('function')
    expect(props.onAsk).toBeUndefined()
  })

  it("puts the selection in the embed's draft as a blockquote and starts the flight", async () => {
    const props = await replyProps()
    act(() => { props.onQuote!('every ninety days', rect) })
    await waitFor(() => expect(composer()).toHaveValue('> every ninety days\n\n'))
    expect(screen.getByTestId('flying-quote')).toHaveTextContent('every ninety days')
  })

  it('focuses the composer once the quote has landed', async () => {
    const props = await replyProps()
    act(() => { props.onQuote!('every ninety days', rect) })
    await waitFor(() => expect(document.activeElement).toBe(composer()))
    expect(composer()).toHaveValue('> every ninety days\n\n')
  })

  it('stacks a second quote below the first and keeps what was typed', async () => {
    const props = await replyProps()
    fireEvent.change(composer(), { target: { value: 'Note' } })
    act(() => { props.onQuote!('alpha', rect) })
    act(() => { assistantProps!.onQuote!('beta', rect) })
    await waitFor(() => expect(composer()).toHaveValue('Note\n\n> alpha\n\n> beta\n\n'))
  })

  it('keeps both of two quotes made in the same tick', async () => {
    const props = await replyProps()
    act(() => {
      props.onQuote!('alpha', rect)
      props.onQuote!('beta', rect)
    })
    await waitFor(() => expect(composer()).toHaveValue('> alpha\n\n> beta\n\n'))
  })

  it('takes a quote back out with one undo, leaving what was typed', async () => {
    const props = await replyProps()
    fireEvent.change(composer(), { target: { value: 'Note' } })
    act(() => { props.onQuote!('alpha', rect) })
    await waitFor(() => expect(composer()).toHaveValue('Note\n\n> alpha\n\n'))
    fireEvent.keyDown(composer(), { key: 'z', ctrlKey: true })
    await waitFor(() => expect(composer()).toHaveValue('Note'))
  })

  it('quotes into the newer draft another tab saved, not the stale one on screen', async () => {
    saveElsewhere('mine and more', '2026-01-02T00:00:00Z')
    const props = await replyProps()
    expect(composer()).toHaveValue('mine and more')
    expect(document.activeElement).not.toBe(composer())
    saveElsewhere('mine', '2026-01-02T00:01:00Z')
    act(() => { props.onQuote!('every ninety days', rect) })
    expect(composer()).toHaveValue('mine\n\n> every ninety days\n\n')
    fireEvent.blur(composer())
    expect(loadDrafts()['embed-s1']).toBe('mine\n\n> every ninety days\n\n')
    fireEvent.keyDown(composer(), { key: 'z', ctrlKey: true })
    expect(composer()).toHaveValue('mine')
  })

  it('undoes a one-character quote alone, keeping the draft just synced from another tab', async () => {
    saveElsewhere('old', '2026-01-02T00:00:00Z')
    const props = await replyProps()
    saveElsewhere('updated', '2026-01-02T00:01:00Z')
    act(() => { props.onQuote!('x', rect) })
    expect(composer()).toHaveValue('updated\n\n> x\n\n')
    fireEvent.keyDown(composer(), { key: 'z', ctrlKey: true })
    expect(composer()).toHaveValue('updated')
  })

  it('undoes a character typed right after a quote alone, keeping the quote', async () => {
    vi.setSystemTime(new Date('2026-01-02T00:00:00Z'))
    const props = await replyProps()
    act(() => { props.onQuote!('alpha', rect) })
    fireEvent.change(composer(), { target: { value: '> alpha\n\nW' } })
    fireEvent.keyDown(composer(), { key: 'z', ctrlKey: true })
    expect(composer()).toHaveValue('> alpha\n\n')
    fireEvent.keyDown(composer(), { key: 'z', ctrlKey: true })
    expect(composer()).toHaveValue('')
  })

  it('offers no Quote while a send is pending and the composer is disabled', async () => {
    let settle!: (receipt: unknown) => void
    mockPost.mockImplementation(() => new Promise(resolve => { settle = resolve }))
    await replyProps()
    fireEvent.change(composer(), { target: { value: 'Note' } })
    fireEvent.click(screen.getByLabelText('Send message'))
    await waitFor(() => expect(composer()).toBeDisabled())
    expect(assistantProps!.onQuote).toBeUndefined()
    await act(async () => { settle({ ok: true, dispatched: true }) })
    await waitFor(() => expect(composer()).toBeEnabled())
    expect(typeof assistantProps!.onQuote).toBe('function')
  })
})
