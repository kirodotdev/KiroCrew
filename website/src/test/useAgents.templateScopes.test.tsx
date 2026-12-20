/**
 * `templateScopes` answers "where does the template of this name come from in
 * this scope", so it reads the catalog rows before `agents` folds a template
 * under a member of its name and before `choices` leaves the conductors out.
 * Save as favorite reads it to decide whether a template needs its chat's project.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, waitFor } from '@testing-library/react'
import { renderHookWithProviders } from './helpers'
import { useAgents } from '../hooks/useAgents'
import { resetCrewModeCatalog } from '../lib/crewMode'
import { api } from '../api/client'

vi.mock('../api/client', () => ({
  api: {
    agentCatalog: vi.fn(),
    kirocrewConfig: vi.fn(),
  },
}))

const ROWS = [
  { name: 'kirocrew', scope: 'global', kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default', description: 'main agent', source: 'kirocrew', selection_kind: 'template' },
  { name: 'reviewer', scope: 'project', kiro_agent: 'reviewer', workspace: 'default', memory_store: 'default', description: 'reviews', source: 'package', selection_kind: 'template' },
  { name: 'reviewer', kiro_agent: 'reviewer', workspace: 'default', memory_store: 'reviewer', description: '', source: 'config', selection_kind: 'member' },
  { name: 'lead', scope: 'global', kiro_agent: 'lead', workspace: 'default', memory_store: 'default', description: 'a conductor', source: 'package', selection_kind: 'template' },
  { name: 'helper', kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'helper', description: '', source: 'config', selection_kind: 'member' },
]

const agentsApi = vi.mocked(api.agentCatalog)
const configApi = vi.mocked(api.kirocrewConfig)

describe('useAgents templateScopes', () => {
  beforeEach(() => {
    agentsApi.mockReset()
    configApi.mockReset()
    configApi.mockResolvedValue({} as never)
  })
  afterEach(() => resetCrewModeCatalog())

  it('lists every template row, one a member of its name hides and a conductor included', async () => {
    agentsApi.mockResolvedValue({ agents: ROWS, default_agent: 'kirocrew', crew_mode_agent: 'lead', conductor_agents: ['lead'] } as never)
    const { result } = renderHookWithProviders(() => useAgents(0))
    await waitFor(() => expect(result.current.agents.length).toBeGreaterThan(0))
    // The fold keeps the member `reviewer`, and the picker leaves `lead` out ...
    expect(result.current.agents.find(a => a.name === 'reviewer')?.selection_kind).toBe('member')
    expect(result.current.choices.map(c => c.name)).not.toContain('lead')
    // ... yet both are templates, each with the scope it resolves from; a
    // member alone is not one.
    expect(Object.fromEntries(result.current.templateScopes)).toEqual({ kirocrew: 'global', lead: 'global', reviewer: 'project' })
  })

  it('answers the binding the rows were listed for, paired with them on every render', async () => {
    const answers: Array<(d: unknown) => void> = []
    agentsApi.mockImplementation(() => new Promise(resolve => { answers.push(resolve) }) as never)
    const renders: Array<{ project: string | null; scopes: Record<string, string> }> = []
    const { result } = renderHookWithProviders(() => {
      const r = useAgents(0, 'chat-1')
      renders.push({ project: r.sessionSource?.project ?? null, scopes: Object.fromEntries(r.templateScopes) })
      return r
    })
    await waitFor(() => expect(answers).toHaveLength(1))
    // Listed for /work/a, where `reviewer` is global.
    act(() => { answers[0]({ agents: [ROWS[0], { ...ROWS[3], name: 'reviewer' }], default_agent: 'kirocrew', session_source: { agent: 'reviewer', agent_kind: 'template', project: '/work/a' } }) })
    await waitFor(() => expect(result.current.sessionSource?.project).toBe('/work/a'))
    // The chat moves; a re-read lists /work/b, whose own `reviewer` shadows it.
    act(() => { result.current.reload() })
    await waitFor(() => expect(answers).toHaveLength(2))
    act(() => { answers[1]({ agents: ROWS.slice(0, 2), default_agent: 'kirocrew', session_source: { agent: 'reviewer', agent_kind: 'template', project: '/work/b' } }) })
    await waitFor(() => expect(result.current.sessionSource?.project).toBe('/work/b'))
    const A = { kirocrew: 'global', reviewer: 'global' }
    const B = { kirocrew: 'global', reviewer: 'project' }
    for (const r of renders) {
      if (r.project === null) expect(r.scopes).toEqual({})
      else expect(r.scopes).toEqual(r.project === '/work/a' ? A : B)
    }
  })

  it('answers no binding when the catalog names none', async () => {
    agentsApi.mockResolvedValue({ agents: ROWS, default_agent: 'kirocrew' } as never)
    const { result } = renderHookWithProviders(() => useAgents(0, 'chat-1'))
    await waitFor(() => expect(result.current.agents.length).toBeGreaterThan(0))
    expect(result.current.sessionSource).toBeNull()
  })

  it('answers each field the catalog names, an unknown kind or a missing field as empty', async () => {
    agentsApi.mockResolvedValue({ agents: ROWS, default_agent: 'kirocrew', session_source: { agent: 'reviewer', agent_kind: 'bot' } } as never)
    const { result } = renderHookWithProviders(() => useAgents(0, 'chat-1'))
    await waitFor(() => expect(result.current.sessionSource).not.toBeNull())
    expect(result.current.sessionSource).toEqual({ agent: 'reviewer', agent_kind: '', project: '' })
  })
})
