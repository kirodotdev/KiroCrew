import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api, type BackgroundSessionRow } from '../api/client'
import { ApiError } from '../api/apiError'
import ScheduleBackgroundSessions from './ScheduleBackgroundSessions'

vi.mock('../components/ErrorNotice', () => ({
  default: (props: { testId?: string; message?: string | null }) => (props.message ? <div data-testid={props.testId}>{props.message}</div> : null),
}))
vi.mock('../api/client', async (importOriginal) => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return { ...mod, api: { backgroundSessions: vi.fn(), stopChatSlot: vi.fn() } }
})

const row = (over: Partial<BackgroundSessionRow>): BackgroundSessionRow => ({
  key: 'nightly', title: 'Nightly sweep', job_id: 'job1', job_name: 'sweeper', created_at: '2026-12-31T10:00:00Z',
  open: true, running: false, mode: 'normal', transcript: true, ...over,
})

function Where() {
  const loc = useLocation()
  return <div data-testid="where">{loc.pathname + loc.search}</div>
}

function renderList() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/schedule']}>
        <Routes>
          <Route path="/schedule" element={<ScheduleBackgroundSessions />} />
          <Route path="/chat" element={<Where />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('ScheduleBackgroundSessions', () => {
  beforeEach(() => {
    vi.mocked(api.backgroundSessions).mockReset()
    vi.mocked(api.stopChatSlot).mockReset()
  })

  it('shows each row with its job, state and mode, Trust visible, in the order the gateway gave', async () => {
    vi.mocked(api.backgroundSessions).mockResolvedValue({
      sessions: [row({ key: 'b', title: 'Second', mode: 'trust', running: true }), row({ key: 'a', title: 'First' })],
      limit: 50, more: false,
    })
    renderList()
    const rows = await screen.findAllByTestId('bg-session-row')
    expect(rows.map(r => within(r).getAllByRole('cell')[0].textContent)).toEqual(['Secondb', 'Firsta'])
    expect(within(rows[0]).getByTestId('bg-session-mode').textContent).toBe('Trust')
    expect(within(rows[0]).getByText('Running')).toBeTruthy()
    expect(within(rows[0]).getByText('sweeper')).toBeTruthy()
    expect(within(rows[1]).getByTestId('bg-session-mode').textContent).toBe('Declined')
  })

  it('keeps a row whose transcript is gone, with no Open', async () => {
    vi.mocked(api.backgroundSessions).mockResolvedValue({
      sessions: [row({ title: '', open: false, running: false, mode: null, transcript: false })],
      limit: 50, more: false,
    })
    renderList()
    const r = await screen.findByTestId('bg-session-row')
    expect(within(r).getByText('Transcript deleted')).toBeTruthy()
    expect(within(r).queryByTestId('bg-session-open')).toBeNull()
    expect(within(r).queryByTestId('bg-session-stop')).toBeNull()
  })

  it('opens the chat by its key', async () => {
    vi.mocked(api.backgroundSessions).mockResolvedValue({ sessions: [row({ key: 'bg:x' })], limit: 50, more: false })
    renderList()
    fireEvent.click(await screen.findByTestId('bg-session-open'))
    expect((await screen.findByTestId('where')).textContent).toBe('/chat?sid=bg%3Ax')
  })

  it('stops an open session with the chat Stop and reads the list again', async () => {
    vi.mocked(api.backgroundSessions).mockResolvedValue({ sessions: [row({ running: true })], limit: 50, more: false })
    vi.mocked(api.stopChatSlot).mockResolvedValue({ ok: true })
    renderList()
    fireEvent.click(await screen.findByTestId('bg-session-stop'))
    await waitFor(() => expect(api.stopChatSlot).toHaveBeenCalledWith('nightly'))
    await waitFor(() => expect(vi.mocked(api.backgroundSessions).mock.calls.length).toBeGreaterThan(1))
  })

  it('says when older rows were left out', async () => {
    vi.mocked(api.backgroundSessions).mockResolvedValue({ sessions: [row({})], limit: 50, more: true })
    renderList()
    expect(await screen.findByText('Showing the newest 50.')).toBeTruthy()
  })

  it('draws nothing for a caller other than the owner', async () => {
    vi.mocked(api.backgroundSessions).mockRejectedValue(new ApiError(403, 'owner only', '', false, false, 'owner_only'))
    const { container } = renderList()
    await waitFor(() => expect(api.backgroundSessions).toHaveBeenCalled())
    await waitFor(() => expect(container.querySelector('[data-testid="schedule-background-sessions"]')).toBeNull())
  })
})
