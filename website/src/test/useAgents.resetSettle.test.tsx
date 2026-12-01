/**
 * A catalog read an earlier test started settles into nothing once the setup has
 * reset module state: the hook that asked for it never takes its rows.
 */
import { describe, it, expect, vi } from 'vitest'
import { renderHookWithProviders } from './helpers'
import { useAgents } from '../hooks/useAgents'
import { runModuleStateResets } from '../lib/moduleStateReset'
import { api } from '../api/client'

vi.mock('../api/client', () => ({
  api: {
    agentCatalog: vi.fn(),
    kirocrewConfig: vi.fn(),
  },
}))

describe('useAgents across a test reset', () => {
  it('takes no rows from a catalog read that settles after the reset', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({} as never)
    let answer!: (v: unknown) => void
    vi.mocked(api.agentCatalog).mockImplementation(() => new Promise((resolve) => { answer = resolve }) as never)
    const { result } = renderHookWithProviders(() => useAgents(0))
    runModuleStateResets()
    answer({ agents: [{ name: 'late', kiro_agent: 'late', workspace: 'default', memory_store: 'default', source: 'kirocrew', selection_kind: 'template' }], default_agent: 'late' })
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(result.current.agents).toEqual([])
  })
})
