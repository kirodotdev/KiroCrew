/**
 * Selecting text in a crew window reply offers Quote, as the local chat does:
 * the window hands its reply rows the shared selection Quote
 * (chat-core/composer/selectionActions), the words land in the window's own
 * draft as `>` lines with the transit flight, and there is no Ask, because the
 * Side Chat would run on this machine rather than on the crew.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, waitFor, fireEvent } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import type { RootState } from '../store'

type AssistantProps = {
  content: string
  onQuote?: (text: string, rect: DOMRect) => void
  onAsk?: (text: string, rect: DOMRect) => void
  onQuoteMessage?: unknown
}
let assistantProps: AssistantProps | null = null
vi.mock('../pages/chat/AssistantMessage', () => ({
  default: (props: AssistantProps) => { assistantProps = props; return <div data-testid="assistant-stub">{props.content}</div> },
}))
vi.mock('../components/FlyingQuote', () => ({
  default: ({ text }: { text: string }) => <div data-testid="flying-quote">{text}</div>,
}))

const mocks = vi.hoisted(() => ({
  crewPeerGet: vi.fn(), crewPeerPost: vi.fn(), listInstances: vi.fn(), instancesCapabilities: vi.fn(), instancesApprovalState: vi.fn(),
}))
// Every other client call (the shared composer's own reads) answers empty.
vi.mock('../api/client', async () => ({
  ApiError: (await vi.importActual<typeof import('../api/client')>('../api/client')).ApiError,
  api: new Proxy(mocks as Record<string | symbol, unknown>, {
    get: (t, prop) => {
      if (!(prop in t)) t[prop] = vi.fn().mockResolvedValue(prop === 'slashCommands' ? [] : {})
      return t[prop]
    },
  }),
  SEARCH_MIN_CHARS: 2,
}))

import CrewChatWindow from '../pages/chat/crew-window/CrewChatWindow'
import { openCrewWindow, closeCrewWindow, useCrewWindow, readCrewDraft, writeCrewDraft } from '../pages/chat/crew-window/crewWindowStore'

class QuietEventSource {
  static CLOSED = 2
  readyState = 0
  close = vi.fn()
  addEventListener() {}
}

function Host() {
  const target = useCrewWindow()
  return target ? <CrewChatWindow target={target} /> : null
}

const TARGET = { instanceId: 'cd-1', key: 'k1' }
const REPLY = 'The deploy key rotates every ninety days.'

function renderWindow(warm: Record<string, unknown> = { 'cd-1': { local_port: 1, token: 't' } }) {
  const store = createTestStore({
    instances: { warm } as unknown as RootState['instances'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}><Provider store={store}><MemoryRouter><Host /></MemoryRouter></Provider></QueryClientProvider>,
  )
}

/** A peer row lands only after two chained queries (capabilities, then the slot detail). */
const PEER_ROW_WAIT = { timeout: 5000 }
const rect = { top: 10, left: 20, width: 5, height: 5 } as DOMRect

beforeEach(() => {
  assistantProps = null
  vi.stubGlobal('EventSource', QuietEventSource)
  sessionStorage.clear()
  writeCrewDraft(TARGET, '')
  const detail = {
    running: false,
    messages: [
      { role: 'user', content: 'When does the key rotate?', ts: 't1', meta: { mid: 'm1' } },
      { role: 'assistant', content: REPLY, ts: 't2', meta: { mid: 'm2' } },
    ],
  }
  mocks.listInstances.mockResolvedValue({ instances: [{ id: 'cd-1', name: 'devbox' }] })
  mocks.crewPeerGet.mockImplementation((_id: string, path: string) =>
    Promise.resolve(path === 'api/chat/slots?crew=all' ? [{ key: 'k1', title: 'Keys', running: false, interrupted: false }] : detail))
  mocks.crewPeerPost.mockReset().mockResolvedValue({ ok: true })
  mocks.instancesCapabilities.mockResolvedValue({ version_match: true, version: '0.9.0', local_version: '0.9.0' })
  mocks.instancesApprovalState.mockResolvedValue({ yolo: false })
  openCrewWindow(TARGET)
})

afterEach(() => {
  act(() => { closeCrewWindow() })
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

async function replyProps(warm?: Record<string, unknown>): Promise<AssistantProps> {
  renderWindow(warm)
  await screen.findByTestId('assistant-stub', {}, PEER_ROW_WAIT)
  await waitFor(() => expect(assistantProps).not.toBeNull())
  return assistantProps!
}

describe('CrewChatWindow selection Quote', () => {
  it('hands the reply row a selection Quote and no Ask', async () => {
    const props = await replyProps()
    expect(typeof props.onQuote).toBe('function')
    expect(props.onAsk).toBeUndefined()
  })

  it('offers no Quote while the crew is offline, since its composer is disabled', async () => {
    // The reply row renders only once the version read matched, so with no
    // warm pane and no connected tunnel this is the settled offline state.
    const props = await replyProps({})
    expect(await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })).toBeDisabled()
    expect(props.onQuote).toBeUndefined()
    expect(props.onQuoteMessage).toBeUndefined()
  })

  it("puts the selection in the window's draft as a blockquote and starts the flight", async () => {
    const props = await replyProps()
    act(() => { props.onQuote!('every ninety days', rect) })
    await waitFor(() => expect(readCrewDraft(TARGET)).toBe('> every ninety days\n\n'))
    expect(screen.getByTestId('flying-quote')).toHaveTextContent('every ninety days')
  })

  it('stacks a second quote below the first and keeps what was typed', async () => {
    writeCrewDraft(TARGET, 'Note')
    const props = await replyProps()
    act(() => { props.onQuote!('alpha', rect) })
    act(() => { assistantProps!.onQuote!('beta', rect) })
    await waitFor(() => expect(readCrewDraft(TARGET)).toBe('Note\n\n> alpha\n\n> beta\n\n'))
  })

  it('keeps both of two quotes made in the same tick', async () => {
    const props = await replyProps()
    act(() => {
      props.onQuote!('alpha', rect)
      props.onQuote!('beta', rect)
    })
    await waitFor(() => expect(readCrewDraft(TARGET)).toBe('> alpha\n\n> beta\n\n'))
  })

  it('quotes into a held rewind edit and leaves the saved draft alone', async () => {
    writeCrewDraft(TARGET, 'my own draft')
    const props = await replyProps()
    mocks.crewPeerPost.mockRejectedValueOnce(new Error('peer refused'))
    const edit = await screen.findByRole('button', { name: 'Edit & Resend' }, PEER_ROW_WAIT)
    fireEvent.click(edit)
    const editor = screen.getByRole('textbox', { name: 'Edit message' })
    fireEvent.change(editor, { target: { value: 'hi again' } })
    fireEvent.keyDown(editor, { key: 'Enter' })
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    await waitFor(() => expect(box).toHaveValue('hi again'))
    act(() => { (assistantProps ?? props).onQuote!('every ninety days', rect) })
    await waitFor(() => expect(box).toHaveValue('hi again\n\n> every ninety days\n\n'))
    expect(readCrewDraft(TARGET)).toBe('my own draft')
  })
})
