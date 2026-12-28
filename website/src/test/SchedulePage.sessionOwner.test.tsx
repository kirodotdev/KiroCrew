import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, waitFor, fireEvent } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import type { CronJob } from '../types'

/**
 * A job's owning session decides chat-side reachability: a job with no owning
 * session is invisible to cron_list in chat. The row names it in the Name
 * cell's hover text, and the detail dialog shows it in full with the sentence
 * that explains the empty state. Both states must read explicitly — the EMPTY
 * one is the point.
 */

const mkJob = (overrides: Partial<CronJob> = {}): CronJob => ({
  id: 'job-1',
  name: 'Nightly report',
  schedule: 'every 1d',
  message: 'send report',
  enabled: true,
  ...overrides,
} as CronJob)

vi.mock('../api/client', () => ({
  api: {
    crons: vi.fn(),
    cronFolders: vi.fn().mockResolvedValue([]),
    deleteCron: vi.fn(),
    batchDeleteCron: vi.fn(),
    createCron: vi.fn().mockResolvedValue({}),
    models: vi.fn().mockResolvedValue([]),
    updateCron: vi.fn().mockResolvedValue({}),
    toggleCron: vi.fn().mockResolvedValue({}),
    runCron: vi.fn().mockResolvedValue({}),
    cronToChat: vi.fn().mockResolvedValue({}),
    cronHistoryAll: vi.fn().mockResolvedValue({ runs: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    // The page now SAYS when the default-agent read fails; an unmocked
    // `api.defaultAgent` would surface that notice in every case here.
    defaultAgent: vi.fn().mockResolvedValue({ default_agent: '' }),
  },
}))

describe('SchedulePage job owner line', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('keeps the owner out of the row text, in either state', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [
        mkJob({ id: 'owned-1', name: 'Owned job', session_key: 'web-abc123' }),
        mkJob({ id: 'ownerless-1', name: 'Ownerless job', session_key: null }),
      ],
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Owned job')).toBeInTheDocument())

    // The row names the job only; the owner is its hover text and its panel.
    expect(screen.queryByText('web-abc123')).not.toBeInTheDocument()
    expect(screen.queryByText('No owning session')).not.toBeInTheDocument()
  })

  it('keeps the name in its own block-truncate span so it still ellipsizes', async () => {
    // The name sits beside the secrets badge in a flex row; a bare name text
    // node would be wrapped in an anonymous box where text-overflow falls back
    // to clip, so the name carries its own block+truncate span.
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({ id: 'owned-1', name: 'Owned job', session_key: 'web-abc123' })],
    })

    renderWithProviders(<SchedulePage />)
    const name = await screen.findByText('Owned job')
    expect(name.tagName).toBe('SPAN')
    expect(name.className).toContain('block')
    expect(name.className).toContain('truncate')
  })

  it('labels the owner key in the row tooltip instead of dumping the bare key', async () => {
    // The hover title is the row's only reading of the owner, and an
    // unlabeled key gives a reader no way to know WHAT the token is. The owned
    // state carries the explicit "Owning session:" label; the ownerless state
    // keeps the explicit copy.
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [
        mkJob({ id: 'owned-1', name: 'Owned job', session_key: 'web-abc123' }),
        mkJob({ id: 'ownerless-1', name: 'Ownerless job', session_key: null }),
      ],
    })

    renderWithProviders(<SchedulePage />)
    const owned = await screen.findByText('Owned job')
    const ownedLines = owned.closest('td')?.getAttribute('title')?.split('\n')
    expect(ownedLines?.[0]).toBe('Owned job')
    expect(ownedLines?.[2]).toBe('Owning session: web-abc123')
    const ownerless = screen.getByText('Ownerless job')
    const ownerlessLines = ownerless.closest('td')?.getAttribute('title')?.split('\n')
    expect(ownerlessLines?.[0]).toBe('Ownerless job')
    expect(ownerlessLines?.[2]).toBe('No owning session')
  })

  it('matches the owner key in the jobs filter', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [
        mkJob({ id: 'owned-1', name: 'Owned job', session_key: 'web-abc123' }),
        mkJob({ id: 'ownerless-1', name: 'Ownerless job', session_key: null }),
      ],
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Owned job')).toBeInTheDocument())

    // A key in the row's tooltip must be findable through the filter box —
    // an affirmative "no jobs match" for a value the row carries is a lie.
    const filter = screen.getByPlaceholderText(/filter/i)
    fireEvent.change(filter, { target: { value: 'web-abc123' } })
    await waitFor(() => expect(screen.queryByText('Ownerless job')).not.toBeInTheDocument())
    expect(screen.getByText('Owned job')).toBeInTheDocument()
  })

  it('shows the owner in full in the detail dialog', async () => {
    const { api } = await import('../api/client')
    const longKey = 'web-0123456789abcdef0123456789abcdef0123456789abcdef'
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({ id: 'owned-1', name: 'Owned job', session_key: longKey })],
    })

    renderWithProviders(<SchedulePage />)
    const row = await screen.findByText('Owned job')
    await act(async () => { row.click() })

    await waitFor(() => expect(screen.getByText('Owning session')).toBeInTheDocument())
    // The dialog is the one full copy of the key; the row has it in its tooltip.
    expect(screen.getAllByText(longKey)).toHaveLength(1)
    // The helper sentence is the OWNERLESS state's explainer; under a live
    // key it would read as a warning about the job in front of the reader.
    expect(screen.queryByText(
      'A job without an owning session is invisible to cron_list in chat and is managed from this page or the CLI.',
    )).not.toBeInTheDocument()
  })

  it('shows the ownerless copy in the detail dialog', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({ id: 'ownerless-1', name: 'Ownerless job', session_key: null })],
    })

    renderWithProviders(<SchedulePage />)
    const row = await screen.findByText('Ownerless job')
    await act(async () => { row.click() })

    await waitFor(() => expect(screen.getByText('Owning session')).toBeInTheDocument())
    // Only the dialog value shows the empty-state copy; the row has it in its tooltip.
    expect(screen.getAllByText('No owning session')).toHaveLength(1)
    // The empty state is exactly where the helper sentence earns its place:
    // it names the consequence (invisible to cron_list) and the remedy
    // (manage from this page or the CLI) — and the value node references it
    // so assistive tech hears it as a hint on the value, not a second label.
    const help = screen.getByText(
      'A job without an owning session is invisible to cron_list in chat and is managed from this page or the CLI.',
    )
    expect(help).toBeInTheDocument()
    expect(help.id).toBe('owning-session-help')
    const dialogEmpty = screen.getAllByText('No owning session').find(
      el => el.getAttribute('aria-describedby') === 'owning-session-help',
    )
    expect(dialogEmpty).toBeTruthy()
  })
})
