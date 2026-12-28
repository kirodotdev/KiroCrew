/**
 * The Crewmates roster's filter reaches a crewmate by the name its card shows:
 * the first Bot, which has no display name of its own, is found by its
 * localized name, and still by its key.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { i18nT } from '../i18n/t'

globalThis.ResizeObserver = class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as typeof ResizeObserver

const mockApi = vi.hoisted(() => ({
  kirocrewAgents: vi.fn(),
  agentsInstalled: vi.fn(),
  workspaces: vi.fn(),
  kirocrewConfig: vi.fn(),
  agentResolvedModel: vi.fn(),
  models: vi.fn(),
  crons: vi.fn(),
  webhooks: vi.fn(),
}))

vi.mock('../api/client', () => ({ api: mockApi }))

import KiroCrewAgentsPage from '../pages/KiroCrewAgentsPage'

const card = (name: string) => i18nT('pages.kiroCrewAgentsPage.edit_crew_named', { name })

beforeEach(() => {
  vi.clearAllMocks()
  mockApi.kirocrewAgents.mockResolvedValue({
    agents: [
      { name: 'mate', kiro_agent: 'kirocrew', workspace: 'member-mate', memory_store: 'default', source: 'kirocrew' },
      { name: 'writer', kiro_agent: 'kirocrew', workspace: 'member-writer', memory_store: 'default', source: 'kirocrew' },
    ],
    default_agent: 'kirocrew',
  })
  mockApi.agentsInstalled.mockResolvedValue([{ name: 'kirocrew' }])
  mockApi.workspaces.mockResolvedValue({ workspaces: [{ name: 'default', dir: 'workspace' }] })
  mockApi.kirocrewConfig.mockResolvedValue({ memory_stores: { default: {} } })
  mockApi.agentResolvedModel.mockResolvedValue({ model: '' })
  mockApi.models.mockResolvedValue([])
  mockApi.crons.mockResolvedValue({ jobs: [] })
  mockApi.webhooks.mockResolvedValue({ tokens: [] })
})

describe('Crewmates roster filter', () => {
  it('finds the first Bot by the name its card shows, and by its key', async () => {
    renderWithProviders(<KiroCrewAgentsPage />)
    const shown = i18nT('components.assistantWelcome.default_name')
    expect(await screen.findByRole('button', { name: card(shown) })).toBeInTheDocument()
    const box = screen.getByRole('textbox', { name: i18nT('pages.kiroCrewAgentsPage.filter_agents') })

    fireEvent.change(box, { target: { value: shown } })
    expect(screen.getByRole('button', { name: card(shown) })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: card('writer') })).toBeNull()

    fireEvent.change(box, { target: { value: 'mate' } })
    expect(screen.getByRole('button', { name: card(shown) })).toBeInTheDocument()
  })
})
