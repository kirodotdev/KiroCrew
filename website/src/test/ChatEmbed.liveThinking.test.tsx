import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { resetEmbedRecoveryForTests } from '../app-sdk/embedSendRecovery'
import { i18nT } from '../i18n/t'

const mockGet = vi.fn()

vi.mock('../app-sdk/index', () => ({
  useAppApi: () => ({ get: (p: string, ...a: unknown[]) => (p.endsWith('/question') ? Promise.resolve({ pending: [] }) : mockGet(p, ...a)), post: vi.fn().mockResolvedValue({}) }),
  useAppInfo: () => ({ name: 'test-app', version: '0', permissions: { api: ['/api/chat'], events: [] } }),
}))

import ChatEmbed from '../app-sdk/ChatEmbed'

const USER = { role: 'user', content: 'why does it fail', ts: '2026-12-07T15:00:00Z', meta: { mid: 'm-1' } }
const TOOL = { role: 'tool', content: '🔧 Running: pytest -q', ts: '2026-12-07T15:00:05Z', meta: { tool_call_id: 'tc-1', output: '1 failed' } }
const read = (messages: unknown[], thinking: string) => ({ messages, running: true, title: 'Demo', thinking })

let queryClient: QueryClient
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

beforeEach(() => {
  vi.clearAllMocks()
  resetEmbedRecoveryForTests()
  Element.prototype.scrollIntoView = vi.fn()
  vi.useFakeTimers()
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})

afterEach(() => {
  queryClient.clear()
  vi.useRealTimers()
})

describe('ChatEmbed live reasoning', () => {
  it.each([
    ['without a tool row', []],
    ['with a tool row', [TOOL]],
  ])('preserves the reasoning row and observes growth %s', async (_name, rows) => {
    mockGet.mockResolvedValue(read([USER, ...rows], 'the fixture order'))
    await act(async () => {
      render(<QueryClientProvider client={queryClient}><ChatEmbed slotKey="slot-1" /></QueryClientProvider>)
    })
    await advance(100)

    const firstRoot = screen
      .getByRole('button', { name: i18nT('pages.chat.thinkingBlock.expand_model_reasoning') })
      .closest('.self-start')
    expect(firstRoot).not.toBeNull()
    expect(screen.queryByTestId('thinking-live-line')).toBeNull()

    mockGet.mockResolvedValue(read([USER, ...rows], 'the fixture order matters here and the next step is clear'))
    await advance(1500)

    expect(mockGet.mock.calls.length).toBeGreaterThan(1)
    const nextRoot = screen
      .getByRole('button', { name: i18nT('pages.chat.thinkingBlock.expand_model_reasoning') })
      .closest('.self-start')
    expect(nextRoot).toBe(firstRoot)
    expect(screen.getByTestId('thinking-live-line')).toBeVisible()
    if (rows.length) expect(screen.getByText('Run tests')).toBeInTheDocument()
  })
})
