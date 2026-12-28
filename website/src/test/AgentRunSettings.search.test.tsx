/**
 * Settings search reaches the Subagent Settings and Pre-started Sessions rows on
 * Settings > Agent. They are drawn from raw inputs and the tab's own CfgNumber and
 * CfgSelect rows, which the registry extractor cannot read, so their entries are
 * hand-written in settingsManual.ts. This pins both halves: a search for the words a
 * person types finds each row, and the row the entry names is on the page for the
 * deep-link highlight to land on.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import type { NavigateFunction } from 'react-router-dom'
import { AgentRunSettings } from '../pages/overview/KiroCrewCfgTab'
import { SETTINGS_REGISTRY } from '../components/commandPalette/settingsRegistry.gen'
import { createSettingsProvider } from '../components/commandPalette/providers/settingsProvider'
import type { SettingsSearchGovernance } from '../components/commandPalette/settingsSearchCore'
import type { Result } from '../components/commandPalette/types'
import { resolveSettingElementStrict } from '../hooks/useSettingHighlight'
import { api } from '../api/client'

vi.mock('../api/client', () => ({
  api: {
    kirocrewConfig: vi.fn(),
    patchConfig: vi.fn(),
    saveKirocrewConfig: vi.fn(),
  },
}))

vi.mock('../providers', () => ({
  useProvider: () => ({ capabilities: { warmPool: true } }),
}))

beforeEach(() => {
  vi.resetAllMocks()
})

const OFFERED: SettingsSearchGovernance = { decisionsEnabled: true, tipsEnabled: true, updateSwitches: { app: true, gateway: true } }

/** Each row's registry id, and its config key, as the page writes it. */
const ROWS: Record<string, string> = {
  'agent.max-concurrent-subagents': 'agent.max_subagents',
  'agent.kept-ready': 'session.pool_size',
  'agent.uses-bot': 'session.pool_agent',
  'agent.retire-after': 'session.pool_ttl_secs',
}

function search(query: string) {
  const spy = vi.fn()
  const provider = createSettingsProvider(spy as unknown as NavigateFunction, OFFERED)
  return { results: provider.search(query) as Result[], spy }
}

describe('Settings search: Subagent Settings and Pre-started Sessions', () => {
  it.each([
    ['max concurrent subagents', 'Max Concurrent Subagents'],
    ['warm pool', 'Kept Ready'],
  ])('a search for "%s" puts %s first', (query, title) => {
    const { results } = search(query)
    expect(results[0]?.title).toBe(title)
  })

  it('opens Settings > Agent with the row highlighted', () => {
    const { results, spy } = search('max concurrent subagents')
    results[0].onActivate()
    const url = spy.mock.calls[0][0] as string
    expect(url).toContain('/settings/agent')
    expect(url).toContain('highlight=agent.max-concurrent-subagents')
  })

  it('offers no turn limit row, which is not a setting', () => {
    expect(SETTINGS_REGISTRY.find(e => e.id === 'agent.max-turns-per-subagent')).toBeUndefined()
    for (const query of ['max turns', 'subagent max turns', 'turn limit']) {
      expect(search(query).results.map(r => r.title), query).not.toContain('Max Turns per Subagent')
    }
  })

  it('lists every row in the registry under its config key', () => {
    for (const [id, configKey] of Object.entries(ROWS)) {
      const entry = SETTINGS_REGISTRY.find(e => e.id === id)
      expect(entry, id).toBeDefined()
      expect(entry).toMatchObject({ tab: 'agent', configKey, settingId: id })
    }
  })

  it('draws the anchor each entry names around its own control', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({
      agents: {},
      agent: { max_subagents: 3, subagent_auto_max: 16 },
      session: { pool_size: 0, pool_agent: '', pool_ttl_secs: 0 },
    } as never)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AgentRunSettings />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    await screen.findByRole('spinbutton', { name: 'Max Concurrent Subagents' })
    for (const id of Object.keys(ROWS)) {
      const entry = SETTINGS_REGISTRY.find(e => e.id === id)!
      const row = resolveSettingElementStrict(entry)
      expect(row, id).not.toBeNull()
      expect(row!.querySelector('input, button'), id).not.toBeNull()
    }
  })
})
