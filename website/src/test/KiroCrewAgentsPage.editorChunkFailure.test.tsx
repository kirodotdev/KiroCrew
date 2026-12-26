/**
 * Customize > Crewmates keeps the crewmate editor mounted while it is closed, so
 * the editor's lazy chunk is fetched when the page mounts. A failed fetch (the
 * gateway restarting, a dropped tunnel) must leave the page standing, and show
 * the failure only once an edit is asked for.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'

const mocks = vi.hoisted(() => ({
  api: {
    kirocrewAgents: vi.fn(), agentsInstalled: vi.fn(), workspaces: vi.fn(), kirocrewConfig: vi.fn(),
    agentResolvedModel: vi.fn(), models: vi.fn(), crons: vi.fn(), webhooks: vi.fn(),
    agentDetail: vi.fn(), skills: vi.fn(), updateKirocrewAgent: vi.fn(),
  },
}))
vi.mock('../api/client', () => ({ api: mocks.api }))
// Vitest rethrows a throwing factory as its own error, so the test reads the
// notice's title rather than the browser's message.
vi.mock('../components/crew/CrewEditorModal', () => { throw new TypeError('chunk fetch failed') })
import KiroCrewAgentsPage from '../pages/KiroCrewAgentsPage'

beforeEach(() => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  Object.values(mocks.api).forEach(mock => mock.mockReset())
  mocks.api.kirocrewAgents.mockResolvedValue({ agents: [{ name: 'oncall', kiro_agent: 'atlas', workspace: 'default', memory_store: 'default' }], default_agent: 'oncall' })
  mocks.api.agentsInstalled.mockResolvedValue([{ name: 'atlas' }])
  mocks.api.workspaces.mockResolvedValue({ workspaces: [{ name: 'default' }] })
  mocks.api.kirocrewConfig.mockResolvedValue({ memory_stores: { default: {} } })
  mocks.api.agentResolvedModel.mockResolvedValue({ model: '' })
  mocks.api.models.mockResolvedValue([])
  mocks.api.crons.mockResolvedValue({ jobs: [] })
  mocks.api.webhooks.mockResolvedValue({ tokens: [] })
  mocks.api.agentDetail.mockResolvedValue({ name: 'atlas', model: 'auto', skills: [], tools: [] })
  mocks.api.skills.mockResolvedValue([])
})

describe('Customize > Crewmates when the editor chunk fails to load', () => {
  it('keeps the roster, then shows the failure over it when a crewmate is opened', async () => {
    renderWithProviders(<KiroCrewAgentsPage />, { route: '/capabilities' })
    const card = await screen.findByTestId('crew-card')
    expect(screen.queryByTestId('crew-editor-chunk-failed')).toBeNull()
    fireEvent.click(card)
    expect(await screen.findByTestId('crew-editor-chunk-failed')).toHaveTextContent('Failed to load')
    expect(screen.getByTestId('crew-card')).toBeInTheDocument()
  })
})
