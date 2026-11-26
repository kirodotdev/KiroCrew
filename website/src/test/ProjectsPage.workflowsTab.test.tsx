// The Task Runner's Workflows tab: Kiro Agent's workflows sit in a fourth tab
// after Compose, From Spec and From YAML, and nowhere under the other three.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, fireEvent, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ProjectsPage from '../pages/ProjectsPage'
import { api } from '../api/client'
import { KAS_PROJECT_STORAGE_KEY } from '../components/workflows/kas/KasWorkflowsPanel'
import { kasControls, kasRow } from './kasFixtures'

vi.mock('../pages/ProjectDetailPage', () => ({ default: () => <div data-testid="project-detail">Detail</div> }))
vi.mock('../components/AgentSelector', () => ({ default: () => <select data-testid="agent-select" aria-label="agent" /> }))

vi.mock('../api/client', () => ({
  api: {
    taskRunnerStatus: vi.fn().mockResolvedValue({ running: false, available: true, runs: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    refineStatus: vi.fn().mockResolvedValue({ status: 'idle', text: '', error: '' }),
    workflowEngine: vi.fn(),
    kasRecipes: vi.fn().mockResolvedValue({ recipes: [] }),
    kasState: vi.fn().mockResolvedValue({ runs: [], approvals: [], revision: 1, recipesRevision: 1 }),
    kasRuns: vi.fn(),
  },
}))

const modes = () => within(screen.getByRole('radiogroup', { name: 'Planning mode' })).getAllByRole('radio')

const done = kasRow({
  workflowId: 'wf-done',
  name: 'docs-pass',
  slotKey: 'chat-1',
  status: 'completed',
  endedAt: '2026-10-16T10:04:00Z',
  controls: kasControls({ display: 'completed', primary: null, canStop: false }),
})

beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
  localStorage.setItem(KAS_PROJECT_STORAGE_KEY, '/p')
  vi.mocked(api.workflowEngine).mockResolvedValue({ engine: 'kas', backend: 'kas', kas_backend: true, kas_workflows: true })
  vi.mocked(api.kasRuns).mockResolvedValue({ runs: [done], approvals: [], revision: 1 })
})

afterEach(() => {
  localStorage.clear()
})

describe('ProjectsPage Workflows tab', () => {
  it('adds Workflows as the fourth tab while Kiro Agent owns workflows', async () => {
    // Given: a gateway whose engine is Kiro Agent
    renderWithProviders(<ProjectsPage />)
    // When: the Task Runner renders
    await waitFor(() => expect(modes()).toHaveLength(4))
    // Then: Workflows follows Compose, From Spec and From YAML
    expect(modes().map(m => m.textContent?.trim())).toEqual(['Compose', 'From Spec', 'From YAML', 'Workflows'])
  })

  it('holds the project, the workflow picker and the runs, without the Agent and Workspace row', async () => {
    // Given: the Task Runner on its Compose tab
    renderWithProviders(<ProjectsPage />)
    expect(await screen.findByRole('textbox', { name: 'Workspace folder' })).toBeInTheDocument()
    // When: the person picks the Workflows tab
    fireEvent.click(await screen.findByTestId('task-runner-workflows-tab'))
    // Then: the tab shows the project's runs under the project field, and no Agent or Workspace row
    expect(await screen.findByRole('heading', { name: 'Runs in this project' })).toBeInTheDocument()
    expect(await screen.findByTestId('kas-run-card')).toHaveTextContent('docs-pass')
    expect(screen.getByRole('textbox', { name: 'Project' })).toHaveValue('/p')
    expect(screen.queryByRole('textbox', { name: 'Workspace folder' })).toBeNull()
    expect(screen.queryByTestId('agent-select')).toBeNull()
  })

  it('draws nothing of the workflows under the Task Runner form on the other tabs', async () => {
    // Given: a gateway whose engine is Kiro Agent
    renderWithProviders(<ProjectsPage />)
    await waitFor(() => expect(modes()).toHaveLength(4))
    for (const name of ['Compose', 'From Spec', 'From YAML']) {
      // When: the person picks one of the Task Runner's own tabs
      fireEvent.click(screen.getByRole('radio', { name }))
      // Then: its form shows with the Workspace row, and no workflow runs
      expect(screen.getByRole('textbox', { name: 'Workspace folder' })).toBeInTheDocument()
      expect(screen.queryByTestId('kas-task-runner-section')).toBeNull()
    }
  })

  it('keeps the three tabs, and Compose for a remembered Workflows tab, while Kiro Agent does not own workflows', async () => {
    // Given: a Workflows tab remembered from earlier, on a gateway whose engine is Crew's
    sessionStorage.setItem('tr-mode', 'workflows')
    vi.mocked(api.workflowEngine).mockResolvedValue({ engine: 'crew', backend: 'kiro-cli' })
    renderWithProviders(<ProjectsPage />)
    // When: the probe answers
    await waitFor(() => expect(api.workflowEngine).toHaveBeenCalled())
    // Then: three tabs, Compose drawn, and nothing read from Kiro Agent
    expect(modes()).toHaveLength(3)
    expect(screen.getByRole('radio', { name: 'Compose' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByRole('textbox', { name: 'Describe your task' })).toBeInTheDocument()
    expect(api.kasRuns).not.toHaveBeenCalled()
    expect(api.kasState).not.toHaveBeenCalled()
  })
})
