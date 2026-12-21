import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import { PREVIEW_AUTOMATIONS } from '../utils/previewFlags'
import type { CronJob } from '../types'

/**
 * The Automations preview lives on its own page. The Schedule page is the same
 * with it on or off: the same markup, and it never asks `/api/automations`.
 */

const job = (id: string, name: string): CronJob => ({
  id, name, schedule: 'Every hour', every_secs: 3600, message: 'm', enabled: true, next_run_ts: 1_900_000_000,
} as CronJob)

vi.mock('../api/client', () => ({
  api: {
    crons: vi.fn(),
    automations: vi.fn(),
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
    defaultAgent: vi.fn().mockResolvedValue({ default_agent: '' }),
  },
}))

/** *html* with React's `useId` values (`:r1d:`) numbered by first use, so two
 *  renders of the same markup compare equal. */
function stableIds(html: string): string {
  const seen = new Map<string, string>()
  return html.replace(/:r[0-9a-z]+:/g, id => {
    if (!seen.has(id)) seen.set(id, `:id${seen.size}:`)
    return seen.get(id)!
  })
}

async function renderPage(): Promise<string> {
  const { container } = renderWithProviders(<SchedulePage />)
  await waitFor(() => expect(screen.getByText('Morning digest')).toBeInTheDocument())
  return stableIds(container.innerHTML)
}

describe('SchedulePage with the Automations preview', () => {
  beforeEach(async () => {
    vi.clearAllMocks()
    localStorage.clear()
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [job('c1', 'Morning digest')] })
  })
  afterEach(() => localStorage.clear())

  it('renders the same page with the preview on as off, and never asks for automations', async () => {
    const { api } = await import('../api/client')
    const off = await renderPage()
    document.body.innerHTML = ''

    localStorage.setItem(PREVIEW_AUTOMATIONS, '1')
    const on = await renderPage()
    expect(on).toBe(off)
    expect(api.automations).not.toHaveBeenCalled()
  })
})
