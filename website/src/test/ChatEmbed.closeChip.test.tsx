/** ChatEmbed's close chip: shown only for a host that set `onCloseOffer`, which owns the
 *  session's lifetime, so a click hands it the label and sends or posts nothing. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const mockGet = vi.fn()
const mockPost = vi.fn()
const mockRaw = vi.fn()

vi.mock('../app-sdk/index', () => ({
  useAppApi: () => ({ get: mockGet, post: mockPost, raw: mockRaw }),
  useAppInfo: () => ({ name: 'host', version: '0', permissions: { api: [], events: [] } }),
}))

import ChatEmbed from '../app-sdk/ChatEmbed'
import { AppSdkContext, type AppSdkContextValue } from '../app-sdk/scopedApi'
import { resetEmbedRecoveryForTests } from '../app-sdk/embedSendRecovery'
import type { ChatEmbedHideKey } from '../app-sdk/chatEmbedHide'

const CLOSE = 'Close — Done here'
const NOTE = 'Add to chat as a note: Wait for CI'

let queryClient: QueryClient

type Props = {
  hide?: readonly ChatEmbedHideKey[]
  onSend?: (m: string) => Promise<unknown>
  onCloseOffer?: (label: string) => void
  closeChip?: { label: string; tone?: 'neutral' | 'danger' }
}

function tree(props: Props = {}) {
  const ctx = {
    api: { get: mockGet, post: mockPost, raw: mockRaw },
    info: { name: 'host', version: '0', permissions: { api: ['/api/chat'], events: [] } },
    subscribe: () => () => {},
    navigate: () => {},
    notify: () => {},
  } as unknown as AppSdkContextValue
  return (
    <QueryClientProvider client={queryClient}>
      <AppSdkContext.Provider value={ctx}>
        <ChatEmbed slotKey="s1" {...props} />
      </AppSdkContext.Provider>
    </QueryClientProvider>
  )
}

async function mount(props?: Props) {
  await act(async () => { render(tree(props)) })
  await act(async () => { vi.advanceTimersByTime(100) })
}

const slot = (running: boolean, reply: string) => ({
  running,
  title: 'Embed',
  messages: [
    { role: 'user', content: 'go', cls: '', ts: '2026-01-01T00:00:01Z' },
    { role: 'assistant', content: reply, cls: '', ts: '2026-01-01T00:00:02Z' },
  ],
  queue: [],
})
const CLOSE_ONLY = 'All done.\n<!-- option-action:close=Done here -->'
const WITH_OPTIONS = 'All done.\n[OPTIONS: Show the log]\n<!-- option-action:close=Done here -->'
const WITH_NOTE = 'All done.\n<!-- option-action:note=Wait for CI -->\n<!-- option-action:close=Done here -->'

const chip = () => screen.queryByRole('button', { name: CLOSE })

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers()
  resetEmbedRecoveryForTests()
  Element.prototype.scrollIntoView = vi.fn()
  mockPost.mockResolvedValue({ ok: true, appended: true, visibleDeferred: false })
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('ChatEmbed close chip', () => {
  it.each([['a close-only reply', CLOSE_ONLY], ['a reply with options', WITH_OPTIONS]])('shows the close chip for %s when the host handles it', async (_name, reply) => {
    mockGet.mockResolvedValue(slot(false, reply))
    await mount({ onCloseOffer: vi.fn() })
    expect(chip()).not.toBeNull()
  })

  it('hands one click to the host with the label, and sends and posts nothing', async () => {
    mockGet.mockResolvedValue(slot(false, WITH_OPTIONS))
    const onSend = vi.fn().mockResolvedValue(undefined)
    const onCloseOffer = vi.fn()
    await mount({ onSend, onCloseOffer })
    await act(async () => { fireEvent.click(chip()!) })
    expect(onCloseOffer.mock.calls).toEqual([['Done here']])
    expect(onSend).not.toHaveBeenCalled()
    expect(mockPost).not.toHaveBeenCalled()
    expect(mockRaw).not.toHaveBeenCalled()
  })

  it('shows no close chip without onCloseOffer', async () => {
    mockGet.mockResolvedValue(slot(false, WITH_OPTIONS))
    await mount()
    expect(chip()).toBeNull()
    expect(screen.queryByText('Show the log')).not.toBeNull()
  })

  it('shows no close chip while a turn runs', async () => {
    mockGet.mockResolvedValue(slot(true, CLOSE_ONLY))
    await mount({ onCloseOffer: vi.fn() })
    expect(screen.getByText('All done.')).toBeInTheDocument()
    expect(chip()).toBeNull()
  })

  it('hides the close chip with the followUps hide key', async () => {
    mockGet.mockResolvedValue(slot(false, CLOSE_ONLY))
    await mount({ onCloseOffer: vi.fn(), hide: ['followUps'] })
    expect(screen.getByText('All done.')).toBeInTheDocument()
    expect(chip()).toBeNull()
  })

  it('shows a neutral "Close" chip when the host names none', async () => {
    mockGet.mockResolvedValue(slot(false, CLOSE_ONLY))
    await mount({ onCloseOffer: vi.fn() })
    expect(chip()).toHaveAttribute('data-tone', 'neutral')
    expect(chip()).toHaveTextContent(CLOSE)
    expect(screen.queryByRole('button', { name: 'Close session — Done here' })).toBeNull()
  })

  it.each([
    ['neutral', { label: 'Hide chat' }, 'Hide chat — Done here', 'neutral'],
    ['danger', { label: 'End session', tone: 'danger' as const }, 'End session — Done here', 'danger'],
  ])('shows the host-named %s chip, one click hands the label over', async (_name, closeChip, name, tone) => {
    mockGet.mockResolvedValue(slot(false, WITH_OPTIONS))
    const onCloseOffer = vi.fn()
    await mount({ onCloseOffer, closeChip })
    const named = screen.getByRole('button', { name })
    expect(named).toHaveAttribute('data-tone', tone)
    expect(named).toHaveTextContent(name)
    expect(named.className.includes('border-danger')).toBe(tone === 'danger')
    await act(async () => { fireEvent.click(named) })
    expect(onCloseOffer.mock.calls).toEqual([['Done here']])
    expect(mockPost).not.toHaveBeenCalled()
  })

  it('drops the close chip once a note pick spent the offer', async () => {
    mockGet.mockResolvedValue(slot(false, WITH_NOTE))
    const onCloseOffer = vi.fn()
    await mount({ onCloseOffer })
    expect(chip()).not.toBeNull()
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: NOTE })) })
    expect(chip()).toBeNull()
    expect(onCloseOffer).not.toHaveBeenCalled()
  })
})
