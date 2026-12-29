import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, screen, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import type { CronJob } from '../types'

// A job whose agent lacks an MCP server its runs used names it on its row, with
// the reason for each server in the row's InfoTip (cron_service/mcp_check).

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
    defaultAgent: vi.fn().mockResolvedValue({ default_agent: '', default_template: '' }),
  },
}))

describe('SchedulePage missing MCP servers on a row', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('names each missing server and gives each reason in its InfoTip', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({
        // Each `reason` differs from its code's catalog text: the tip words the code.
        mcp_missing: [
          { server: 'github', reason: 'backend text', code: 'not_set_up' },
          { server: 'jira', reason: 'backend text', code: 'program_not_found' },
          { server: 'notion', reason: 'backend text', code: 'not_signed_in' },
          { server: 'wiki', reason: 'backend text', code: 'switched_off' },
        ],
      })],
    })

    renderWithProviders(<SchedulePage />)

    const line = await screen.findByTestId('cron-mcp-missing')
    expect(line).toHaveTextContent('Missing MCP: github, jira, notion, wiki')
    expect(line.hasAttribute('title')).toBe(false)
    const reasons = 'github: not set up; jira: program not found; '
      + 'notion: not signed in on the Connections page; wiki: switched off on the MCP Servers page'
    const glyph = within(line).getByRole('button', { name: 'More information' })
    expect(glyph.getAttribute('title')).toBe(reasons)

    act(() => glyph.focus())
    expect(await screen.findByRole('tooltip')).toHaveTextContent(reasons)

    // A tap on the glyph pins the tip and leaves the job's detail closed; a
    // click on the label opens it.
    fireEvent.click(glyph)
    expect(screen.getByRole('tooltip')).toHaveTextContent(reasons)
    expect(screen.queryByRole('dialog')).toBeNull()
    fireEvent.click(within(line).getByText('Missing MCP: github, jira, notion, wiki'))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
  })

  it('gives the backend reason for a missing or an unknown code', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({
        // An older gateway sends no code; a newer one may send a code this page lacks.
        mcp_missing: [
          { server: 'github', reason: 'gone from this host' },
          { server: 'notion', reason: 'grant expired', code: 'grant_expired' as never },
        ],
      })],
    })

    renderWithProviders(<SchedulePage />)

    const line = await screen.findByTestId('cron-mcp-missing')
    const glyph = within(line).getByRole('button', { name: 'More information' })
    expect(glyph.getAttribute('title')).toBe('github: gone from this host; notion: grant expired')
  })

  it('shows nothing for a job that lacks nothing', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob({ mcp_missing: null })] })

    renderWithProviders(<SchedulePage />)

    await screen.findByText('Nightly report')
    expect(screen.queryByTestId('cron-mcp-missing')).toBeNull()
  })
})
