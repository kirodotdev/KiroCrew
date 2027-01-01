/**
 * The Older Sessions preview draws a row the way the live chat would: a steer
 * taken back and a scheduled wake-up are not drawn as the reader's words, a
 * carried quote sits in its own card above the typed reply, a teammate's row
 * sits on the other side under their name, and an assistant reply keeps its
 * single line breaks.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import type { ReactElement } from 'react'

const mocks = vi.hoisted(() => ({
  sessionPreview: vi.fn(),
  sharedCrewViewer: vi.fn(),
  sharedCrewCapabilities: vi.fn(),
  sharedCrewMode: vi.fn(),
  sharedCrewPeople: vi.fn(),
  listApps: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mocks }))

import HistoryPreviewModal from '../pages/chat-sidebar/HistoryPreviewModal'
import type { SessionPreview } from '../api/client/sessions'
import { ALL_UNAVAILABLE } from '../api/sharedCrewUi'
import { prependQuote } from '../chat-core/composer/messageQuote'

const person = (id: string, name: string) => ({ id, kind: 'human' as const, display: { name, login: '', captured_at: null } })
const OWNER = person('p_own', 'owner@example.com')
const ANA = person('p_ana', 'ana@example.com')

function preview(messages: SessionPreview['messages']): SessionPreview {
  return { key: 'k', title: 'T', messages, has_more: false }
}

function mount(ui: ReactElement) {
  const state = { dashboard: { slots: [] } }
  const store = { getState: () => state, subscribe: () => () => {}, dispatch: (a: unknown) => a }
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    <Provider store={store as any}>
      <QueryClientProvider client={qc}>{ui}</QueryClientProvider>
    </Provider>,
  )
}

const open = () => mount(<HistoryPreviewModal target={{ key: 'k', title: 'T' }} onClose={() => {}} onResume={() => {}} />)

beforeEach(() => {
  vi.clearAllMocks()
  mocks.listApps.mockResolvedValue([])
  mocks.sharedCrewViewer.mockResolvedValue(OWNER)
  mocks.sharedCrewCapabilities.mockResolvedValue({ ...ALL_UNAVAILABLE, attribution: 'available', shared_crew_preview: true })
  mocks.sharedCrewPeople.mockResolvedValue({ schema_version: 1, directory: { state: 'unavailable' }, people: [{ principal: ANA, sources: ['observed'], is_viewer: false }] })
  mocks.sharedCrewMode.mockResolvedValue({
    schema_version: 1, mode: 'network', crew_id: 'crew-a', viewer: OWNER,
    team_config: { state: 'not_configured', reason: '', capability: '', cause: '' },
    console: { state: 'not_offered', url: '' }, adapters: {}, workload_identity_ref: 'unavailable',
  })
})

describe('HistoryPreviewModal draws rows as the chat does', () => {
  it('leaves out a retracted steer, its kept attachment included', async () => {
    mocks.sessionPreview.mockResolvedValue(preview([
      { role: 'user', content: '', meta: { steer: true, steerState: 'retracted', files: ['/home/user/uploads/withdrawn.png'] } },
      { role: 'assistant', content: 'after the steer' },
    ]))
    open()
    const list = await screen.findByRole('list', { name: 'Transcript' })
    expect(within(list).getByText('after the steer')).toBeTruthy()
    expect(list.querySelector('img')).toBeNull()
    expect(list.querySelectorAll('li')).toHaveLength(1)
  })

  it('leaves out a scheduled wake-up prompt', async () => {
    mocks.sessionPreview.mockResolvedValue(preview([
      { role: 'user', content: 'GATEWAY WAKE PROMPT', meta: { wake: { envelope: [] } } },
      { role: 'assistant', content: 'woke up' },
    ]))
    open()
    expect(await screen.findByText('woke up')).toBeTruthy()
    expect(screen.queryByText('GATEWAY WAKE PROMPT')).toBeNull()
  })

  it('draws a carried quote in its own card and only the typed reply below it', async () => {
    const quote = { role: 'assistant' as const, text: 'the quoted answer' }
    mocks.sessionPreview.mockResolvedValue(preview([
      { role: 'user', content: prependQuote('my reply', quote), meta: { quote } },
    ]))
    open()
    const card = await screen.findByTestId('quote-card-sent')
    expect(within(card).getByText(/the quoted answer/)).toBeTruthy()
    expect(screen.getByText('my reply')).toBeTruthy()
    // The block is not drawn a second time as the user's own words.
    expect(screen.queryByText(/^> /)).toBeNull()
  })

  it('puts a teammate\'s row on the start side under their name', async () => {
    mocks.sessionPreview.mockResolvedValue(preview([
      { role: 'user', content: 'from ana', meta: { author: ANA } },
      { role: 'user', content: 'from me', meta: { author: OWNER } },
    ]))
    open()
    // Placement settles on the capabilities, mode and viewer reads; the name also
    // waits for the People read. One wait covers both, whatever order they land in.
    await waitFor(() => {
      expect(screen.getByText('from ana').closest('.self-start')).not.toBeNull()
      expect(screen.getByTestId('message-byline').textContent).toContain('ana@example.com')
    }, { timeout: 5000 })
    expect(screen.getByText('from me').closest('.self-end')).not.toBeNull()
  })

  it('names an app\'s row in a personal Crew', async () => {
    mocks.sharedCrewCapabilities.mockResolvedValue(ALL_UNAVAILABLE)
    mocks.sessionPreview.mockResolvedValue(preview([
      { role: 'user', content: 'from the app', meta: { turnActor: 'app', appLabel: 'notes' } },
    ]))
    open()
    expect(await screen.findByText('from the app')).toBeTruthy()
    expect(await screen.findByTestId('message-app-sender')).toBeTruthy()
  })

  it('gives a quoted short reply a width floor', async () => {
    const quote = { role: 'assistant' as const, text: 'a long quoted passage '.repeat(10).trim() }
    mocks.sessionPreview.mockResolvedValue(preview([{ role: 'user', content: prependQuote('OK', quote), meta: { quote } }]))
    open()
    const card = await screen.findByTestId('quote-card-sent')
    expect(card.closest('.self-end')?.className).toContain('min-w-[min(16rem,100%)]')
  })

  it('keeps single line breaks in an assistant reply', async () => {
    mocks.sessionPreview.mockResolvedValue(preview([{ role: 'assistant', content: 'first value\nsecond value' }]))
    open()
    const list = await screen.findByRole('list', { name: 'Transcript' })
    await waitFor(() => expect(list.querySelector('br')).not.toBeNull())
  })
})
